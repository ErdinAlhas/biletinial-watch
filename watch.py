#!/usr/bin/env python3
"""Biletinial'de izlenen oyunların seçili şehirlerdeki seanslarını kontrol eder.

Satışa açık (soldout olmayan) ya da yeni eklenmiş bir seans görürse Telegram'a mesaj
gönderir; Mac'te çalışıyorsa ayrıca bildirim gösterir, ses çalar ve sayfayı açar.

Telegram bilgileri TELEGRAM_TOKEN / TELEGRAM_CHAT_ID ortam değişkenlerinden
(GitHub Actions'ta Secrets), yoksa yandaki telegram.json dosyasından okunur.
"""
import html as htmllib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# İzlenen oyunlar. cities: sayfadaki data-city-url değeri -> bildirimde görünen ad
# ("*" anahtarı sayfadaki tüm şehirleri ekler; adları sayfadan alınır)
SHOWS = [
    {
        "name": "Birbirimizi Hiç Göremeyecekmişiz",
        "url": "https://biletinial.com/tr-tr/tiyatro/birbirimizi-hic-goremeyecekmisiz",
        "cities": {
            "istanbul-anadolu": "İstanbul Anadolu",
        #    "ankara": "Ankara",  # test amaçlı eklendi
        },
    },
    {
        "name": "Sevgili Arsız Ölüm (Dirmit)",
        "url": "https://biletinial.com/tr-tr/tiyatro/sevgili-arsiz-olum-dirmit-moda",
        "cities": {
            "istanbul-avrupa": "İstanbul Avrupa",
            "istanbul-anadolu": "İstanbul Anadolu",
        },
    },
]
# Satışta seans olmayan şehirler, günde yalnızca bu saatlerde tek bir "Henüz Bilet Yok"
# Telegram mesajında toplanır. Mac o saatte uykudaysa uyandıktan sonraki ilk kontrolde gelir.
# Bu mesajı tamamen kapatmak için listeyi boşaltın: NO_TICKET_TIMES = []
NO_TICKET_TIMES = ["00:05", "12:05"]
# GitHub Actions'ta iki kontrol arasında bundan uzun süre geçmişse Telegram'a uyarı gönderir
DELAY_WARN_MINUTES = 20
# Üst üste bu kadar kontrolde biletinial sayfası alınamazsa Telegram'a uyarı gönderir
FAIL_ALERT_RUNS = 3
STATE = Path(__file__).with_name("state.json")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

ROW_RE = re.compile(r'<div class="row sv2-row"[^>]*>', re.S)
ATTR_RE = re.compile(r'data-([a-z-]+)="([^"]*)"')


def log(msg):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


TELEGRAM_CFG = Path(__file__).with_name("telegram.json")  # {"token": "...", "chat_id": ...}


def telegram_cfg():
    token, chat_id = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat_id:
        return {"token": token, "chat_id": chat_id}
    if TELEGRAM_CFG.exists():
        return json.loads(TELEGRAM_CFG.read_text())
    return {}


def push_telegram(title, text, click=None):
    try:
        cfg = telegram_cfg()
        if not cfg.get("token") or not cfg.get("chat_id"):
            log("UYARI: Telegram bilgileri bulunamadı, mesaj gönderilmedi")
            return
        # Başlık ve oyun adları kalın (Telegram HTML biçimi)
        esc = htmllib.escape
        body_text = esc(text)
        for name in sorted({s["name"] for s in SHOWS}, key=len, reverse=True):
            body_text = body_text.replace(esc(name), f"<b>{esc(name)}</b>")
        msg = f"<b>{esc(title)}</b>\n{body_text}" + (f"\n{esc(click)}" if click else "")
        body = {"chat_id": cfg["chat_id"], "text": msg, "parse_mode": "HTML",
                "disable_web_page_preview": True}
        req = urllib.request.Request(f"https://api.telegram.org/bot{cfg['token']}/sendMessage",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:
        log(f"HATA: Telegram mesajı gönderilemedi: {type(e).__name__}")


def notify(title, text, open_url=None):
    push_telegram(title, text, open_url)
    if sys.platform != "darwin":  # GitHub Actions vb.: sadece Telegram
        return
    t = text.replace('"', "'")
    subprocess.run(["osascript", "-e",
                    f'display notification "{t}" with title "{title}" sound name "Glass"'])
    subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"])
    if open_url:
        subprocess.run(["open", open_url])


def fetch(url, attempts=3):
    """Sayfayı indirir; geçici bağlantı hatalarında birkaç kez yeniden dener."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "tr-TR,tr"})
    for i in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            if i == attempts:
                raise
            log(f"UYARI: sayfa alınamadı ({e}), {i + 1}. deneme yapılacak")
            time.sleep(5 * i)


def no_ticket_slot(now):
    """Şu ana kadar gelinmiş en son "Henüz Bilet Yok" saati (ör. '2026-12-13 00:05')."""
    times = sorted(NO_TICKET_TIMES)
    today = now.strftime("%Y-%m-%d")
    past = [t for t in times if f"{today} {t}" <= now.strftime("%Y-%m-%d %H:%M")]
    if past:
        return f"{today} {past[-1]}"
    return f"{(now - timedelta(days=1)):%Y-%m-%d} {times[-1]}"


def check_show(show, state, known, notified, seen, no_ticket):
    name, url = show["name"], show["url"]
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    try:
        html = fetch(url)
    except Exception as e:
        log(f"HATA [{name}]: sayfa alınamadı: {e}")
        return False

    rows = [dict(ATTR_RE.findall(m.group(0))) for m in ROW_RE.finditer(html)]
    warned = set(state.get("warned_empty", []) if isinstance(state.get("warned_empty"), list) else [])
    if not rows:
        log(f"UYARI [{name}]: hiç seans satırı bulunamadı (sayfa yapısı değişmiş olabilir)")
        if slug not in warned:
            notify("Bilet izleyici", f"{name}: sayfada seans bulunamadı, yapı değişmiş olabilir.")
            warned.add(slug)
        state["warned_empty"] = sorted(warned)
        return False
    state["warned_empty"] = sorted(warned - {slug})

    cities = {k: v for k, v in show["cities"].items() if k != "*"}
    if "*" in show["cities"]:
        for r in rows:
            c = r.get("city-url")
            if c and c not in cities:
                cities[c] = htmllib.unescape(r.get("city-name") or c)
    for city, label in cities.items():
        mine = [r for r in rows if r.get("city-url") == city]
        key = f"{slug}:{city}"
        first_run = key not in seen

        available = [r for r in mine if r.get("status") != "soldout"]
        new_ids = [r for r in mine if r["seance-id"] not in known]

        summary = ", ".join(f'{r.get("start", "")[:16]}={r.get("status")}' for r in mine) or "seans yok"
        log(f"[{name}] {label}: {summary}")

        to_alert = [r for r in available if r["seance-id"] not in notified]
        if to_alert:
            when = ", ".join(r.get("start", "")[:16].replace("T", " ") for r in to_alert)
            notify(f"🎭 BİLET VAR! {name} - {label}", f"Satışta: {when}", url)
            log(f"BİLDİRİM [{name}] {label}: satışa açık seans(lar): {when}")
            notified |= {r["seance-id"] for r in to_alert}
        elif new_ids and not first_run:
            when = ", ".join(r.get("start", "")[:16].replace("T", " ") for r in new_ids)
            notify(f"🎭 Yeni seans eklendi: {name} - {label}", f"{when}", url)
            log(f"BİLDİRİM [{name}] {label}: yeni seans(lar): {when}")

        if not available:
            no_ticket.append(f"• {name} - {label}")

        # Tekrar tükenen seanslar yeniden açılırsa yine haber versin
        notified -= {r["seance-id"] for r in mine if r.get("status") == "soldout"}
        known |= {r["seance-id"] for r in mine}
        seen.add(key)
    return True


def gh_run_starts(since=None):
    """GitHub Actions'ta bu iş akışının önceki çalışmalarının başlama zamanları (UTC, yeniden eskiye).

    since verilmezse yalnızca en son birkaç çalışma döner. GitHub dışında None döner.
    """
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not (os.environ.get("GITHUB_ACTIONS") and repo and token):
        return None
    current = os.environ.get("GITHUB_RUN_ID")
    starts = []
    for page in range(1, 6):
        q = {"per_page": 100 if since else 5, "page": page}
        if since:
            q["created"] = ">=" + since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/actions/workflows/watch.yml/runs?"
            + urllib.parse.urlencode(q),
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            runs = json.loads(r.read())["workflow_runs"]
        starts += [datetime.strptime(x["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                   for x in runs if str(x["id"]) != current]
        if not since or len(runs) < 100:
            break
    return sorted(starts, reverse=True)


def check_delay():
    """Önceki kontrolden bu yana çok uzun süre geçtiyse (GitHub gecikmesi) Telegram'a uyarır."""
    try:
        prev = gh_run_starts()
        if not prev:
            return
        gap = (datetime.now(timezone.utc) - prev[0]).total_seconds() / 60
        if gap > DELAY_WARN_MINUTES:
            push_telegram("⚠️ Kontrol gecikti", f"Son kontrolden bu yana {gap:.0f} dakika geçti.")
            log(f"UYARI: kontrol gecikti ({gap:.0f} dk), Telegram'a bildirildi")
    except Exception as e:
        log(f"HATA: gecikme kontrolü yapılamadı: {type(e).__name__}")


def health_summary(since):
    """since'ten bu yana kaç kontrol yapıldığını ve en uzun arayı anlatan satır (GitHub dışında boş)."""
    try:
        starts = gh_run_starts(since)
        if starts is None:
            return ""
        times = sorted(starts + [datetime.now(timezone.utc)])
        gaps = [(b - a).total_seconds() / 60 for a, b in zip(times, times[1:])]
        longest = f", en uzun ara {max(gaps):.0f} dk" if gaps else ""
        return f"Son 12 saatte {len(times)} kontrol yapıldı{longest}."
    except Exception as e:
        log(f"HATA: durum özeti alınamadı: {type(e).__name__}")
        return ""


def main():
    if os.environ.get("TEST_MESSAGE") == "true":
        where = "GitHub Actions" if os.environ.get("GITHUB_ACTIONS") else "bu bilgisayar"
        push_telegram("Test mesajı", f"Bilet izleyici {where} üzerinden çalışıyor.")
        log("TEST: Telegram test mesajı gönderildi")

    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    check_delay()
    known = set(state.get("known_ids", []))
    notified = set(state.get("notified_ids", []))

    # Eski kayıtlar (şehir adı tek başına) ilk oyuna aittir
    first_slug = SHOWS[0]["url"].rstrip("/").rsplit("/", 1)[-1]
    if "cities_seen" in state:
        old_seen = state["cities_seen"]
    else:
        old_seen = ["istanbul-anadolu"] if "known_ids" in state else []
    seen = {c if ":" in c else f"{first_slug}:{c}" for c in old_seen}
    # Eski tek-oyun warned_empty (True/False) biçimini dönüştür
    if not isinstance(state.get("warned_empty"), list):
        state["warned_empty"] = [first_slug] if state.get("warned_empty") else []

    no_ticket = []
    ok = [check_show(show, state, known, notified, seen, no_ticket) for show in SHOWS]

    # Erişim hatası: üst üste FAIL_ALERT_RUNS kontrolde sayfa alınamazsa bir kez Telegram'a uyar
    if all(ok):
        state["fail_streak"] = 0
    else:
        state["fail_streak"] = state.get("fail_streak", 0) + 1
        if state["fail_streak"] == FAIL_ALERT_RUNS:
            push_telegram("⚠️ Biletinial'e erişilemiyor",
                          f"Son {FAIL_ALERT_RUNS} kontrolde sayfa alınamadı. Erişim düzelene kadar bilet kontrolü yapılamıyor.")
            log("UYARI: üst üste erişim hatası, Telegram'a bildirildi")

    # Kontrol eksik kaldıysa "Henüz Bilet Yok" saatini harcama; sonraki başarılı kontrolde gönderilsin
    if NO_TICKET_TIMES and all(ok):
        slot = no_ticket_slot(datetime.now())
        if "no_ticket_slot" not in state:
            state["no_ticket_slot"] = slot  # ilk kurulumda hemen göndermesin, sıradaki saati beklesin
        elif state["no_ticket_slot"] != slot:
            if no_ticket:
                since = datetime.strptime(state["no_ticket_slot"], "%Y-%m-%d %H:%M").astimezone()
                summary = health_summary(since)
                push_telegram("Henüz Bilet Yok", "\n".join(no_ticket) + (f"\n\n{summary}" if summary else ""))
                log(f"BİLDİRİM: 'Henüz Bilet Yok' Telegram'a gönderildi ({len(no_ticket)} satır)")
            state["no_ticket_slot"] = slot

    state["known_ids"] = sorted(known)
    state["notified_ids"] = sorted(notified)
    state["cities_seen"] = sorted(seen)
    STATE.write_text(json.dumps(state, indent=2))
    return 0  # erişim hataları Telegram'la bildiriliyor; GitHub'ın "failed" e-postalarına gerek yok


if __name__ == "__main__":
    sys.exit(main())
