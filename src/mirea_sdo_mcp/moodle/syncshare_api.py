"""Явный запрос статистики текущего окна по протоколу SyncShare 2.24.1."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx
from playwright.async_api import Page

from .. import config
from . import syncshare

_ENDPOINT = "https://syncshare.ru/api/v2/quiz/solution"
_MARKS = {0: "incorrect", 1: "partially_correct", 2: "correct"}
_METADATA = r"""([cmid, attempt]) => {
    const body = document.body.classList;
    const url = new URL(location.href);
    if (url.origin !== 'https://online-edu.mirea.ru' || !body.contains('cmid-'+cmid)
        || url.searchParams.get('attempt') !== String(attempt)
        || !['/mod/quiz/attempt.php', '/mod/quiz/review.php'].includes(url.pathname)) return null;
    const course = [...body].find(c => /^course-\d+$/.test(c));
    if (!course) return null;
    const ids = {};
    for (const q of document.querySelectorAll('div.que')) {
        const input = q.querySelector('input.questionflagpostdata');
        const original = new URLSearchParams(input?.dataset.originalValue || '');
        const params = new URLSearchParams(input?.value || '');
        const id = original.get('qid') || params.get('actualQid') || params.get('qid');
        ids[q.id] = [/^\d+$/.test(id) ? Number(id) : null, q.classList[1]];
    }
    return [Number(course.slice(7)), ids];
}"""


def _hash(text: str) -> int:
    # JS charCodeAt работает с 16-битными кодовыми единицами.
    raw = re.sub(r"[\s:.,!?*+/\-]", "", text.lower()).encode("utf-16-le")
    return 7 + 31 * sum(a + (b << 8) for a, b in zip(raw[::2], raw[1::2]))


def _combine(*numbers: int) -> int:
    # Сдвиг JS преобразует операнд в знаковый int32.
    return 7 + sum(((n << 5) + 2**31) % 2**32 - 2**31 - n for n in numbers)


def identity(q: dict[str, Any], kind: str) -> str | None:
    base = _hash(q["text"])
    if kind == "shortanswer":
        return str(base)
    if kind == "match" and q.get("rows"):
        return str(_combine(base, *(_hash(row["label"]) for row in q["rows"])))
    if kind in {"multichoice", "truefalse"} and q.get("options"):
        options = [_hash(re.sub(r"^[a-z]\.\s+", "", s)) for s in q["options"]]
        return str(_combine(base, _combine(*options)))
    return None


def _groups(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ValueError("Неверный формат SyncShare")
    groups = []
    for group in raw:
        item: dict[str, Any] = {"statistics": [], "suggestions": []}
        if isinstance(group.get("anchor"), list):
            item["anchor"] = [s for s in group["anchor"] if isinstance(s, str)]
        for field in ("submissions", "suggestions"):
            for row in group.get(field) or []:
                if not isinstance(row.get("label"), str):
                    continue
                verdict = _MARKS.get(row.get("correctness"), "unknown")
                record = {"label": row["label"], "verdict": verdict}
                count, confidence = row.get("count"), row.get("confidence")
                if field == "submissions" and type(count) is int and count >= 0:
                    item["statistics"].append(dict(record, count=count))
                if (
                    field == "suggestions"
                    and type(confidence) in (float, int)
                    and 0 <= confidence <= 1
                ):
                    item["suggestions"].append(
                        dict(record, confidence_percent=round(100 * confidence, 2))
                    )
        if item["statistics"] or item["suggestions"]:
            groups.append(item)
    return groups


async def fetch(
    client: httpx.AsyncClient,
    questions: list[dict[str, Any]],
    metadata: dict[str, Any],
    course: int,
    cmid: int,
    attempt: int,
    user: int,
) -> str:
    available = False
    for question in questions:
        qid, kind = metadata.get(question["id"], (None, None))
        digest = identity(question, kind)
        question["syncshare"] = []
        if not digest or not qid:
            question["syncshare_status"] = "unsupported" if not digest else "missing_id"
            continue
        params = dict(
            client="2.24.1",
            host="online-edu.mirea.ru",
            courseId=str(course),
            quizId=str(cmid),
            attemptId=str(attempt),
            moodleId=str(user),
            questionId=str(qid),
            questionIdentity=digest,
            questionType=kind,
        )
        try:
            response = await client.get(_ENDPOINT, params=params, follow_redirects=False)
            response.raise_for_status()
            groups = _groups(response.json())
        except (httpx.HTTPError, AttributeError, ValueError, TypeError):
            question["syncshare_status"] = "unavailable"
            return "partial" if available else "unavailable"
        question["syncshare"] = groups
        question["syncshare_status"] = "available" if groups else "no_hints"
        available |= bool(groups)
        if len(questions) > 1:
            await asyncio.sleep(config.REQUEST_DELAY)
    return "available" if available else "no_hints"


async def enrich(
    page: Page, questions: list[dict[str, Any]], cmid: int, attempt: int, user: int
) -> str:
    if not syncshare.profile_dir() or not user or not attempt:
        return "unavailable"
    meta = await page.evaluate(_METADATA, [cmid, attempt])
    if not meta or not meta[0]:
        return "unavailable"
    # Отдельный клиент без cookies Moodle, авторизации расширения и телеметрии.
    async with httpx.AsyncClient(
        timeout=6, headers={"User-Agent": "MIREA-SDO-MCP (SyncShare integration)"}
    ) as client:
        return await fetch(client, questions, meta[1], meta[0], cmid, attempt, user)
