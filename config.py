"""Конфигурация «Пульта проектов»."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"
DB_PATH = DATA_DIR / "pulse.db"
ENV_PATH = BASE_DIR / ".env"


def _load_env(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env(ENV_PATH)

DOMAIN = os.getenv("PULSE_DOMAIN", "svoysluzhba.ru")
SITE_DB_PATH = Path(
    os.getenv("SITE_DB_PATH", "/home/andreyka/Projects/SiteForSVO/var/app.db")
)

TOKEN = os.getenv("YD_OAUTH_TOKEN", "")
METRIKA_COUNTER_ID = int(os.getenv("METRIKA_COUNTER_ID", "115283363") or 0)

DIRECT_API_BASE = "https://api.direct.yandex.ru/json/v5"
METRIKA_API_BASE = "https://api-metrika.yandex.net"

HOST = os.getenv("PULSE_HOST", "127.0.0.1")
PORT = int(os.getenv("PULSE_PORT", "8787"))

DOMAIN_INTERVAL = int(os.getenv("PULSE_DOMAIN_INTERVAL", "60") or 60)
DIRECT_INTERVAL = int(os.getenv("PULSE_DIRECT_INTERVAL", "120") or 120)
METRIKA_INTERVAL = int(os.getenv("PULSE_METRIKA_INTERVAL", "120") or 120)

PUBLISH_ENABLED = os.getenv("PULSE_PUBLISH_ENABLED", "0") == "1"
PUBLISH_INTERVAL = int(os.getenv("PULSE_PUBLISH_INTERVAL", "300") or 300)
PUBLISH_REPO = os.getenv("PULSE_PUBLISH_REPO", "EnotWorld/pulse")
PUBLISH_PASSWORD = os.getenv("PULSE_STATIC_PASSWORD", "")

# Telegram-уведомления через бота «Ритм» (те же переменные, что у сайта).
RITM_BOT_TOKEN = os.getenv("RITM_BOT_TOKEN", "").strip()
try:
    RITM_OWNER_ID = int((os.getenv("RITM_OWNER_ID") or "0").strip() or 0)
except ValueError:
    RITM_OWNER_ID = 0
TELEGRAM_ENABLED = (
    os.getenv("PULSE_TELEGRAM_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}
    and bool(RITM_BOT_TOKEN)
    and RITM_OWNER_ID > 0
)
# Сколько подряд неудачных проверок ждать, прежде чем поднять тревогу «домен недоступен».
DOMAIN_FAIL_THRESHOLD = max(1, int(os.getenv("PULSE_DOMAIN_FAIL_THRESHOLD", "2") or 2))

RETENTION_DAYS = int(os.getenv("PULSE_RETENTION_DAYS", "7") or 7)
STATS_DAYS = 30

# Порядок целей Метрики: сначала воронка, потом дополнительные события.
GOALS = [
    {"key": "form_start", "id": 740224312, "title": "Начал заполнять форму"},
    {"key": "form_submit", "id": 740223973, "title": "Отправил заявку"},
    {"key": "qualified_lead", "id": 740224329, "title": "Квалифицированный лид"},
    {"key": "contract_signed", "id": 740224333, "title": "Контракт подписан"},
    {"key": "phone_click", "id": 740224239, "title": "Клик по телефону"},
    {"key": "consultation_done", "id": 740224354, "title": "Консультация проведена"},
]
FUNNEL_KEYS = ["form_start", "form_submit", "qualified_lead", "contract_signed"]

DEFAULT_CITIES = [
    ("moscow", "Москва"),
    ("spb", "Санкт-Петербург"),
    ("kazan", "Казань"),
    ("ekaterinburg", "Екатеринбург"),
    ("novosibirsk", "Новосибирск"),
    ("rostov", "Ростов-на-Дону"),
    ("krasnodar", "Краснодар"),
    ("samara", "Самара"),
]

CONTENT_MARKER = "своя служба"

# Человекочитаемые названия каналов Метрики (dimension ym:s:lastsignTrafficSource).
CHANNEL_LABELS = {
    "ad": "Реклама",
    "referral": "Переходы по ссылкам",
    "direct": "Прямые заходы",
    "organic": "Поисковые системы",
    "social": "Соцсети",
    "email": "Почта",
    "messenger": "Мессенджеры",
    "saved": "Сохранённые страницы",
    "internal": "Внутренние переходы",
    "undefined": "Не определено",
}


def get_hosts() -> list[dict]:
    """Список хостов для мониторинга: основной, www, лендинг и активные города."""
    hosts: list[dict] = [
        {"host": DOMAIN, "label": "Основной сайт", "group": "main"},
        {"host": f"www.{DOMAIN}", "label": "www", "group": "main"},
        {"host": f"land.{DOMAIN}", "label": "Лендинг", "group": "land"},
    ]
    cities: list[tuple[str, str]] = []
    if SITE_DB_PATH.exists():
        try:
            conn = sqlite3.connect(f"file:{SITE_DB_PATH}?mode=ro", uri=True, timeout=3)
            try:
                rows = conn.execute(
                    "SELECT slug, name FROM cities WHERE is_active = 1 ORDER BY id"
                ).fetchall()
                cities = [(str(r[0]), str(r[1])) for r in rows]
            finally:
                conn.close()
        except Exception:
            cities = []
    if not cities:
        cities = list(DEFAULT_CITIES)
    for slug, name in cities:
        hosts.append(
            {"host": f"{slug}.{DOMAIN}", "label": name, "group": "city", "slug": slug}
        )
    return hosts
