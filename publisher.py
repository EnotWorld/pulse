"""Публикация зашифрованной статической версии «Пульта» на GitHub Pages.

Идея: данные дашборда шифруются паролем (PBKDF2 + AES-GCM) в браузере,
поэтому публичный репозиторий и GitHub Pages не раскрывают статистику
без пароля. Сайт — один коммит в ветке gh-pages, который перезаписывается
при каждой публикации (amend + force-push).
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from config import (
    BASE_DIR,
    PUBLISH_ENABLED,
    PUBLISH_PASSWORD,
    PUBLISH_REPO,
    STATIC_DIR,
)
from overview import build_overview
from sitebuild import render_index_html

BUILD_DIR = BASE_DIR / "build" / "pages"
SITE_BRANCH = "gh-pages"
PAGES_URL = f"https://{PUBLISH_REPO.split('/')[0].lower()}.github.io/{PUBLISH_REPO.split('/')[1]}/"


def encrypt_payload(obj: dict, password: str) -> dict:
    salt = os.urandom(16)
    iv = os.urandom(12)
    iterations = 210_000
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations
    )
    key = kdf.derive(password.encode("utf-8"))
    plain = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ct = AESGCM(key).encrypt(iv, plain, None)
    b64 = lambda b: base64.b64encode(b).decode("ascii")  # noqa: E731
    return {
        "v": 1,
        "kdf": "PBKDF2-SHA256",
        "iter": iterations,
        "salt": b64(salt),
        "iv": b64(iv),
        "ct": b64(ct),
    }


def build_site() -> Path:
    """Собирает статику и зашифрованный слепок данных в build/pages."""
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    for child in BUILD_DIR.iterdir():
        if child.name == ".git":
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()

    shutil.copytree(STATIC_DIR, BUILD_DIR / "static")
    (BUILD_DIR / "index.html").write_text(render_index_html(), encoding="utf-8")
    (BUILD_DIR / ".nojekyll").write_text("", encoding="utf-8")
    (BUILD_DIR / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")

    now = int(time.time())
    packages = {"7": build_overview(7), "30": build_overview(30)}
    payload = encrypt_payload(
        {"v": 1, "generated_at": now, "packages": packages}, PUBLISH_PASSWORD
    )
    data_dir = BUILD_DIR / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "overview.json.enc").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    return BUILD_DIR


def _git(args: list[str], timeout: int = 120) -> str:
    env = dict(os.environ)
    env["PATH"] = "/home/andreyka/.local/bin:" + env.get("PATH", "/usr/bin:/bin")
    proc = subprocess.run(
        ["git", *args],
        cwd=str(BUILD_DIR),
        text=True,
        capture_output=True,
        timeout=timeout,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {proc.stderr.strip()[:500]}")
    return proc.stdout.strip()


def push_site() -> None:
    remote = f"https://github.com/{PUBLISH_REPO}.git"
    if not (BUILD_DIR / ".git").exists():
        _git(["init", "-b", SITE_BRANCH])
        _git(["config", "user.name", "Pulse Publisher"])
        _git(["config", "user.email", "pulse@localhost"])
        _git(["remote", "add", "origin", remote])
    _git(["add", "-A"])
    has_head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=str(BUILD_DIR), capture_output=True
    ).returncode == 0
    message = f"pulse snapshot {time.strftime('%Y-%m-%d %H:%M:%S')}"
    if has_head:
        _git(["commit", "--amend", "-m", message, "--no-verify"])
    else:
        _git(["commit", "-m", message, "--no-verify"])
    _git(["push", "--force", "origin", f"{SITE_BRANCH}:{SITE_BRANCH}"], timeout=180)


async def publish_static() -> bool:
    """Собирает и публикует статическую копию. Возвращает True при успехе."""
    if not PUBLISH_ENABLED:
        return False
    if not PUBLISH_PASSWORD or not PUBLISH_REPO:
        raise RuntimeError("Не заданы PULSE_STATIC_PASSWORD / PULSE_PUBLISH_REPO")
    await asyncio.to_thread(build_site)
    await asyncio.to_thread(push_site)
    return True


if __name__ == "__main__":
    if not PUBLISH_PASSWORD or not PUBLISH_REPO:
        raise SystemExit("Заполните PULSE_STATIC_PASSWORD и PULSE_PUBLISH_REPO в .env")
    build_site()
    push_site()
    print(f"Опубликовано: {PAGES_URL}")
