"""Сборка index.html с версионированными ссылками на статику (cache-busting)."""
from __future__ import annotations

import hashlib
from functools import lru_cache

from config import STATIC_DIR

ASSETS = (
    "static/fonts.css",
    "static/app.css",
    "static/vendor/echarts.min.js",
    "static/app.js",
)


def _hash(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


@lru_cache(maxsize=8)
def _render(cache_key: str) -> str:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for rel in ASSETS:
        path = STATIC_DIR / rel.removeprefix("static/")
        html = html.replace(f'"{rel}"', f'"{rel}?v={_hash(path)}"')
        html = html.replace(f"'{rel}'", f"'{rel}?v={_hash(path)}'")
    return html


def render_index_html() -> str:
    key = "|".join(
        f"{rel}:{(STATIC_DIR / rel.removeprefix('static/')).stat().st_mtime_ns}"
        for rel in ASSETS
    ) + f"|{(STATIC_DIR / 'index.html').stat().st_mtime_ns}"
    return _render(key)
