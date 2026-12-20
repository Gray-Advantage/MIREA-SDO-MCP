"""Ответы по номерам видимых вариантов. В Moodle нумерация полей иная."""

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from playwright.async_api import Page

from ..client import SdoError

SNAPSHOT = Path(__file__).with_name("quiz_page.js").read_text(encoding="utf-8")
Answer = str | list[int] | list[int | str]


def validate(questions: list[dict[str, Any]], answers: Mapping[str, Answer]) -> None:
    if not answers:
        raise SdoError("Укажи ответы текущей страницы.")
    by_id = {q["id"]: q for q in questions}
    for key, value in answers.items():
        if not re.fullmatch(r"question-\d+-\d+", key) or key not in by_id:
            raise SdoError("Вопроса нет на текущей странице. Обнови get_quiz_state.")
        q = by_id[key]
        kind = q["kind"]
        if kind == "text" and isinstance(value, str) and value.strip():
            continue
        if (
            kind == "cloze"
            and isinstance(value, list)
            and value
            and len(value) == len(q["rows"])
            and all(
                (isinstance(part, str) and part.strip())
                if row["options"] is None
                else (type(part) is int and 1 <= part <= len(row["options"]))
                for part, row in zip(value, q["rows"])
            )
        ):
            continue
        if isinstance(value, list) and value and all(type(i) is int for i in value):
            value = cast(list[int], value)
            if kind in {"match", "gapselect"}:
                rows = q["rows"]
                if len(value) == len(rows) and all(
                    1 <= i <= len(row["options"]) for i, row in zip(value, rows)
                ):
                    continue
            n = len(q.get("options", []))
            if len(set(value)) == len(value) and min(value) >= 1 and max(value) <= n:
                if kind == "multiple" or (kind == "single" and len(value) == 1):
                    continue
                if kind == "ordering" and len(value) == n:
                    continue
                if (
                    kind == "ddwtos"
                    and [q["groups"][i - 1] for i in value] == q["targets"]
                ):
                    continue
        raise SdoError(
            f"{key} ({kind}) — проверь формат и номера вариантов, нумерация с 1."
        )


async def fill(page: Page, question: dict[str, Any], value: Answer) -> None:
    """Работаем штатными элементами формы, включая кнопки сортировки Moodle."""
    root = page.locator(f"#responseform #{question['id']}")
    if isinstance(value, str):
        field = root.locator(
            ".answer input[type=text]:visible, .answer input[type=number]:visible, .answer textarea:visible"
        )
        await field.fill(value)
        await field.blur()
        return
    if question["kind"] == "cloze":
        inputs = root.locator(
            ".formulation input[type=text]:visible, .formulation input[type=number]:visible, "
            ".formulation select:visible"
        )
        for pos, part in enumerate(value):
            if isinstance(part, str):
                await inputs.nth(pos).fill(part)
                await inputs.nth(pos).blur()
            else:
                await inputs.nth(pos).select_option(index=part)
        return
    value = cast(list[int], value)
    if question["kind"] in {"match", "gapselect"}:
        area = ".formulation" if question["kind"] == "gapselect" else ".answer"
        fields = root.locator(f"{area} select:visible")
        for pos, index in enumerate(value):
            await fields.nth(pos).select_option(index=index)
    elif question["kind"] == "ddwtos":
        # Moodle moves words in the DOM after each drop. Select by stable class.
        words = [
            root.locator(
                f".formulation .draghome.group{group}.choice{choice}:not(.dragplaceholder)"
            )
            for group, choice in zip(question["groups"], question["choices"])
        ]
        for pos, chosen in enumerate(question["answer"]):
            if chosen and chosen != value[pos]:
                await words[chosen - 1].press("Escape")
                await root.locator(f".formulation .drop.place{pos + 1}").wait_for(
                    state="visible"
                )
        for pos, index in enumerate(value):
            if question["answer"][pos] != index:
                await words[index - 1].drag_to(
                    root.locator(f".formulation .drop.place{pos + 1}")
                )
                await root.locator(
                    f".formulation .placed.inplace{pos + 1}:not(.beingdragged)"
                ).wait_for(state="visible")
    elif question["kind"] == "ordering":
        items = root.locator(".sortablelist > li:visible")
        current = list(range(1, len(value) + 1))
        for target, original in enumerate(value):
            pos = current.index(original)
            for i in range(pos, target, -1):
                await (
                    items.nth(i).locator('button[data-action="move-backward"]').click()
                )
            current.insert(target, current.pop(pos))
    elif question["kind"] == "single":
        await (
            root.locator(".answer input[type=radio]:visible").nth(value[0] - 1).check()
        )
    else:
        boxes = root.locator(".answer input[type=checkbox]:visible")
        for i in range(len(question["options"])):
            await boxes.nth(i).set_checked(i + 1 in value)


def verify(before: dict[str, Any], after: dict[str, Any], value: Answer) -> None:
    kind = before["kind"]
    if kind == "ordering" and isinstance(value, list):
        if after.get("options") == [
            before["options"][i - 1] for i in cast(list[int], value)
        ]:
            return
    elif after.get("answer") == (sorted(value) if kind == "multiple" else value):
        return
    raise SdoError(
        f"Ответ на {before['id']} не подтверждён в форме. Перечитай get_quiz_state."
    )
