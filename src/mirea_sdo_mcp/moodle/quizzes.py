"""Тесты: список по курсу и сведения о тесте (только просмотр)."""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup

from ..client import SdoClient, SdoError, absolute
from . import html
from .index import index

_ID_RE = re.compile(r"[?&]id=(\d+)")


async def list_quizzes(client: SdoClient, course_id: int) -> list[dict[str, Any]]:
    soup = await client.get_html(f"/mod/quiz/index.php?id={int(course_id)}")
    return parse_index(soup, int(course_id))


def parse_index(soup: Any, course_id: int) -> list[dict[str, Any]]:
    """Разбирает таблицу /mod/quiz/index.php. Без сети — только разметка."""
    table = soup.select_one('div[role="main"] table') or soup.select_one("table")
    if table is None:
        return []

    result: list[dict[str, Any]] = []
    section = ""
    for tr in table.select("tr")[1:]:
        cells = tr.select("th, td")
        if not cells:
            continue
        values = [html.text_of(html.strip_noise(c)).replace("\n", " ").strip() for c in cells]
        if values[0]:
            section = values[0]
        link = tr.select_one('a[href*="view.php"]')
        match = _ID_RE.search(link["href"]) if link else None
        result.append(
            {
                "cmid": int(match.group(1)) if match else None,
                "name": values[1] if len(values) > 1 else "",
                "section": section,
                "closes": _blank(values[2] if len(values) > 2 else ""),
                "grade": _blank(values[3] if len(values) > 3 else ""),
                "url": absolute(f"/mod/quiz/view.php?id={match.group(1)}") if match else None,
                "course_id": course_id,
            }
        )
    return [r for r in result if r["name"]]


async def get_quiz(
    client: SdoClient, cmid: int, course_id: int | None = None
) -> dict[str, Any]:
    """Читает условия теста, по возможности без полного индекса курсов."""
    if course_id is None:
        info = await index.get(client, cmid)
    else:
        quizzes = await list_quizzes(client, course_id)
        match = next((item for item in quizzes if item["cmid"] == cmid), None)
        if match is None:
            raise SdoError(f"В курсе {course_id} нет доступного теста с cmid={cmid}.")
        info = match
    soup = await client.get_html(f"/mod/quiz/view.php?id={int(cmid)}")
    return {
        "cmid": int(cmid),
        "name": info["name"],
        "type": "quiz",
        "course_id": info["course_id"],
        "section": info.get("section"),
        "url": f"/mod/quiz/view.php?id={int(cmid)}",
        **parse_view(soup),
    }


def parse_view(soup: BeautifulSoup) -> dict[str, Any]:
    """В Moodle встречаются и отдельные карточки, и общая таблица попыток."""
    main = html.main_region(soup)
    button = soup.select_one(
        'form[action$="/startattempt.php"]:not(#mod_quiz_preflight_form) button:not([disabled])'
    )
    attempts = []
    for table in soup.select(".card table.quizreviewsummary"):
        card = table.find_parent(class_="card")
        if not card:
            continue
        review = card.select_one('form[action$="/review.php"] input[name="attempt"]')
        value = str(review.get("value", "")) if review else ""
        attempts.append(
            {
                "title": html.text_of(card.select_one(".card-title")),
                "details": html.key_value_table(table),
                "review_attempt_id": int(value) if value.isdecimal() else None,
            }
        )

    legacy: list[list[str]] = []
    for table in soup.select('div[role="main"] table:not(.quizreviewsummary)'):
        rows = html.table_rows(table)
        if rows and "попыт" in " ".join(rows[0]).lower():
            legacy = rows
            break
    return {
        "attempt_button": html.text_of(button) or None,
        "attempts": attempts,
        "attempts_table": legacy,
        "text": html.text_of(html.strip_noise(main)) if main is not None else "",
    }


def _blank(value: str) -> str | None:
    return None if value in {"", "-", "—"} else value
