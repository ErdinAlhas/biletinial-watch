#!/usr/bin/env python3
"""Telegram bot kurulumu: token'ı sorar, bot'a yazdığınız mesajdan chat_id'yi bulur,
telegram.json'a kaydeder ve bir test mesajı gönderir.

Kullanım: python3 telegram_setup.py
"""
import getpass
import json
import os
import urllib.request
from pathlib import Path

CFG = Path(__file__).with_name("telegram.json")


def api(token, method, body=None):
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                 data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


token = getpass.getpass("BotFather'ın verdiği token'ı yapıştırın (ekranda görünmez): ").strip()
me = api(token, "getMe")["result"]
print(f"Bot bulundu: @{me['username']}")
input(f"Telegram'da @{me['username']} bot'unu açıp 'Başlat'a (/start) basın, sonra Enter'a basın...")

updates = api(token, "getUpdates")["result"]
chats = [u["message"]["chat"] for u in updates if "message" in u]
if not chats:
    raise SystemExit("Bot'a gelen mesaj bulunamadı. Bot'a bir mesaj yazıp tekrar deneyin.")
chat = chats[-1]
print(f"Sohbet bulundu: {chat.get('first_name', '')} {chat.get('last_name', '')} (id {chat['id']})")

CFG.write_text(json.dumps({"token": token, "chat_id": chat["id"]}))
os.chmod(CFG, 0o600)
api(token, "sendMessage", {"chat_id": chat["id"],
                           "text": "🎭 Bilet izleyici bağlandı. Bilet çıkınca buradan haber vereceğim."})
print(f"Kaydedildi: {CFG}\nTelegram'a test mesajı gönderildi.")
