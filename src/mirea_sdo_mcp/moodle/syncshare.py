"""Опциональное чтение меню SyncShare в отдельном профиле Firefox."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from playwright.async_api import Page
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .. import config

_ADDON = Path(__file__).with_name("syncshare_reader")
_READ = """() => {
    let result = null;
    const receive = event => { result = event.detail; };
    document.addEventListener("mirea-sdo-hints", receive, {once:true});
    document.dispatchEvent(new Event("mirea-sdo-read-hints"));
    document.removeEventListener("mirea-sdo-hints", receive);
    return result;
}"""


def profile_dir() -> Path | None:
    path = config.STATE_DIR / "quiz-firefox"
    if (
        config.BASE_URL == "https://online-edu.mirea.ru"
        and (path / "extensions/syncshare@naloaty.me.xpi").is_file()
    ):
        return path
    return None


async def install_reader(profile: Path) -> bool:
    """Временно подключает локальный модуль чтения до открытия СДО."""
    try:
        async with asyncio.timeout(5):
            port = int(json.loads((profile / "WebDriverBiDiServer.json").read_text())["ws_port"])
            async with connect(
                f"ws://127.0.0.1:{port}/session", proxy=None, close_timeout=1
            ) as socket:
                commands = [
                    ("session.new", {"capabilities": {}}),
                    (
                        "webExtension.install",
                        {"extensionData": {"type": "path", "path": str(_ADDON)}},
                    ),
                    ("session.end", {}),
                ]
                for seq, (method, params) in enumerate(commands, start=1):
                    await socket.send(json.dumps(dict(id=seq, method=method, params=params)))
                    response = json.loads(await socket.recv())
                    if response.get("id") != seq or response.get("type") != "success":
                        return False
    except (OSError, WebSocketException, KeyError, ValueError, TypeError):
        return False
    return True


async def enrich(page: Page, questions: list[dict[str, Any]]) -> str:
    """Статистика доступна только в попытке. Не блокирует тест при отсутствии подсказок."""
    raw = await page.evaluate(_READ)
    if not isinstance(raw, str):
        return "unavailable"
    try:
        menus = json.loads(raw)
    except ValueError:
        return "unavailable"
    if not isinstance(menus, dict):
        return "unavailable"
    for question in questions:
        question["syncshare"] = menus.get(question["id"], [])
    return "available" if any(q["syncshare"] for q in questions) else "no_hints"
