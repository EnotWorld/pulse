"""Уведомления в Telegram через личного бота «Ритм» (sendMessage).

Использует те же переменные, что и сайт: RITM_BOT_TOKEN и RITM_OWNER_ID.
Токен нигде не логируется и не попадает в сообщения.
"""
from __future__ import annotations

import logging

import httpx

from config import RITM_BOT_TOKEN, RITM_OWNER_ID, TELEGRAM_ENABLED

logger = logging.getLogger("pulse.notifier")
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

MAX_MESSAGE_LEN = 4096


def is_configured() -> bool:
    return bool(TELEGRAM_ENABLED and RITM_BOT_TOKEN and RITM_OWNER_ID > 0)


async def send_telegram(text: str, *, transport: httpx.AsyncBaseTransport | None = None) -> bool:
    """Отправить сообщение владельцу. Возвращает True при успехе."""
    message = (text or "").strip()
    if not is_configured() or not message:
        return False
    payload = {
        "chat_id": RITM_OWNER_ID,
        "text": message[:MAX_MESSAGE_LEN],
        "disable_web_page_preview": True,
    }
    try:
        async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{RITM_BOT_TOKEN}/sendMessage", json=payload
            )
            response.raise_for_status()
            body = response.json()
            if not body.get("ok"):
                logger.warning("Ритм: Telegram вернул ok=false")
                return False
            return True
    except httpx.HTTPStatusError as exc:
        logger.warning("Ритм: Telegram HTTP %s", exc.response.status_code)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Ритм: ошибка отправки (%s)", type(exc).__name__)
    return False


async def notify(text: str) -> bool:
    """Отправить уведомление, если интеграция настроена (иначе молча пропустить)."""
    if not is_configured():
        return False
    ok = await send_telegram(text)
    if not ok:
        logger.warning("Ритм: уведомление не отправлено")
    return ok


if __name__ == "__main__":
    import asyncio
    import sys

    msg = " ".join(sys.argv[1:]).strip() or "Пульт проектов: тестовое уведомление — связь с ботом «Ритм» работает."
    if not is_configured():
        raise SystemExit("RITM_BOT_TOKEN / RITM_OWNER_ID не заданы в .env — уведомления выключены")
    ok = asyncio.run(send_telegram(msg))
    print("отправлено" if ok else "не отправлено")
