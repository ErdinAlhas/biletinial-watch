#!/usr/bin/env python3
"""Ortak durum bilgisiyle bilet kontrolü: Mac ve GitHub Actions aynı state.json'ı kullanır.

Her çalışmada:
  1. GitHub'daki 'state' dalından state.json alınır,
  2. watch.py çalıştırılır,
  3. state.json değiştiyse 'state' dalına geri gönderilir. Diğer taraf araya girmişse
     iki durum birleştirilip yeniden denenir; böylece aynı bilet iki kez bildirilmez.

Kullanım: python3 sync_state.py
"""
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE / "state.json"
BRANCH = "state"
ON_GITHUB = bool(os.environ.get("GITHUB_ACTIONS"))
WHO = "GitHub" if ON_GITHUB else "Mac"


def log(msg):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} [{WHO}] {msg}", flush=True)


def git(*args, input=None, check=True):
    env = dict(os.environ,
               GIT_AUTHOR_NAME=f"biletinial-watch ({WHO})", GIT_COMMITTER_NAME=f"biletinial-watch ({WHO})",
               GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com",
               GIT_COMMITTER_EMAIL="41898282+github-actions[bot]@users.noreply.github.com")
    r = subprocess.run(["git", *args], cwd=HERE, input=input, capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args[0]}: {r.stderr.strip()}")
    return r


def fetch_remote():
    """Uzak 'state' dalındaki durum ve commit'i döndürür; dal yoksa ({}, None)."""
    shallow = git("rev-parse", "--is-shallow-repository").stdout.strip() == "true"
    args = ["fetch", "-q"] + (["--depth=1"] if shallow else []) + [
        "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}"]
    r = git(*args, check=False)
    if r.returncode != 0:
        if "couldn't find remote ref" in r.stderr:
            return {}, None
        raise RuntimeError(f"git fetch: {r.stderr.strip()}")
    commit = git("rev-parse", f"origin/{BRANCH}").stdout.strip()
    shown = git("show", f"{commit}:state.json", check=False)
    return (json.loads(shown.stdout) if shown.returncode == 0 else {}), commit


def merge(remote, local):
    """İki tarafın durumunu birleştirir: bilinen/bildirilen seanslar birleşimi, en yeni 'Henüz Bilet Yok' saati."""
    out = dict(remote)
    out.update(local)
    for key in ("known_ids", "notified_ids", "cities_seen", "warned_empty"):
        if isinstance(remote.get(key), list) or isinstance(local.get(key), list):
            out[key] = sorted(set(remote.get(key) or []) | set(local.get(key) or []))
    slots = [s for s in (remote.get("no_ticket_slot"), local.get("no_ticket_slot")) if s]
    if slots:
        out["no_ticket_slot"] = max(slots)
    return out


def push(local, remote, base):
    for _ in range(3):
        if local == remote:
            return "değişmedi"
        blob = git("hash-object", "-w", "--stdin", input=json.dumps(local, indent=2)).stdout.strip()
        tree = git("mktree", input=f"100644 blob {blob}\tstate.json\n").stdout.strip()
        commit = git("commit-tree", tree, "-m", f"Durum güncellemesi ({WHO})",
                     *(["-p", base] if base else [])).stdout.strip()
        if git("push", "-q", "origin", f"{commit}:refs/heads/{BRANCH}", check=False).returncode == 0:
            return "GitHub'a kaydedildi"
        # Diğer taraf bu arada kaydetmiş: güncel hali al, birleştir, tekrar dene
        remote, base = fetch_remote()
        local = merge(remote, local)
    raise RuntimeError("durum 3 denemede kaydedilemedi")


def main():
    try:
        remote, base = fetch_remote()
    except Exception as e:
        # İnternet yoksa (ör. Mac çevrimdışı) eski durumla kontrol yapıp çift bildirim riskine girme
        log(f"HATA: ortak durum alınamadı, kontrol atlandı: {e}")
        return 1 if ON_GITHUB else 0

    if remote:
        STATE.write_text(json.dumps(remote, indent=2))
    elif STATE.exists():
        STATE.unlink()

    rc = subprocess.run([sys.executable, str(HERE / "watch.py")], cwd=HERE).returncode

    try:
        local = json.loads(STATE.read_text()) if STATE.exists() else {}
        log(f"Durum: {push(local, remote, base)}")
    except Exception as e:
        log(f"HATA: durum kaydedilemedi: {e}")
        return 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
