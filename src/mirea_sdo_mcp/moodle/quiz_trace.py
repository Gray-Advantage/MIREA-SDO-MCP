"""Пассивная диагностика одной ручной попытки в отдельном Firefox."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from playwright.async_api import Error as BrowserError
from playwright.async_api import Page

from .. import config
from . import quiz_answers
from .quiz_window import QuizWindow, _number, _stage

# Никаких нажатий клавиш, значений произвольных полей, ссылок или скрытых форм.
_LISTEN = r"""
({origin, cmid}) => {
    if (top !== self || location.origin !== origin ||
        !/^\/mod\/quiz\/(view|attempt|summary|review)\.php$/.test(location.pathname)) return;
    const belongs = () => document.body?.classList.contains('cmid-' + cmid)
        && (!location.pathname.endsWith('/view.php') || new URL(location.href).searchParams.get('id') === String(cmid));
    for (const kind of ['click', 'change', 'submit', 'drop']) {
        document.addEventListener(kind, e => {
            if (!belongs() || !e.isTrusted || !(e.target instanceof Element)) return;
            const t = e.target, q = t.closest('.que');
            if (t.matches('input[type=password]')) return;
            const controls = {
                start: '.quizstartbuttondiv, #mod_quiz_preflight_form',
                next: '#mod_quiz-next-nav', previous: '#mod_quiz-prev-nav',
                finish: '#frm-finishattempt', confirm: '.modal button[data-action=save]',
                nav: '.qnbutton', order: '.sortablelist', answer: '.que .answer',
                form: '#responseform', review: 'form[action$="/review.php"]',
                back: 'form[action$="/attempt.php"]'
            };
            const control = Object.keys(controls).find(k => t.closest(controls[k]));
            if (control || q) void window.sdoQuizAction(kind, control || 'question', q?.id || '');
        }, true);
    }
}
"""
# Во время набора текста ждём ухода из поля, чтобы не сохранять промежуточный ввод.
_SNAPSHOT = (
    """cmid => {
    if (!document.body?.classList.contains('cmid-' + cmid)
        || document.readyState === 'loading'
        || document.activeElement?.matches('.que input[type=text],.que textarea,.que input[type=number]')) return null;
    const state = ("""
    + quiz_answers.SNAPSHOT
    + """)();
    const flags = {};
    for (const key of ['thispage','nextpage','timeup','finishattempt']) {
        const input = document.querySelector('#responseform input[name='+key+'], #frm-finishattempt input[name='+key+']');
        if (input && /^-?[0-9]{1,6}$/.test(input.value)) flags[key] = Number(input.value);
    }
    const controls = {};
    for (const action of ["move-backward", "move-forward", "save"]) {
        controls[action] = document.querySelectorAll('button[data-action="'+action+'"]').length;
    }
    controls.start = document.querySelectorAll('.quizstartbuttondiv form button[type=submit]').length;
    controls.preflight = document.querySelectorAll('#mod_quiz_preflight_form [name=submitbutton]').length;
    controls.finish = document.querySelectorAll('form#frm-finishattempt button').length;
    controls.response = document.querySelectorAll('#responseform').length;
    let syncshare = null;
    const receive = event => {
        if (typeof event.detail === 'string') syncshare = JSON.parse(event.detail);
    };
    document.addEventListener("mirea-sdo-visible", receive, {once:true});
    document.dispatchEvent(new Event("mirea-sdo-observe"));
    document.removeEventListener("mirea-sdo-visible", receive);
    return {...state, flags, controls, syncshare};
}"""
)


class QuizTrace:
    def __init__(self, directory: Path) -> None:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / datetime.now().strftime("quiz-%Y%m%d-%H%M%S-%f.jsonl")
        self.path.touch(mode=0o600, exist_ok=False)
        self._states: dict[Page, dict[str, Any]] = {}

    def record(self, event: str, **data: Any) -> None:
        row = {
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": event,
            **data,
        }
        with self.path.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _action(
        self, source: dict[str, Any], kind: str, control: str, question: str
    ) -> None:
        page = source["page"]
        if not _stage(page) or source["frame"] != page.main_frame:
            return
        if kind not in ("click", "change", "submit", "drop"):
            return
        if control not in (
            "start",
            "next",
            "previous",
            "finish",
            "confirm",
            "nav",
            "order",
            "answer",
            "form",
            "review",
            "back",
            "question",
        ):
            return
        if isinstance(question, str) and re.fullmatch(
            r"(?:question-\d+-\d+)?", question
        ):
            self.record(kind, stage=_stage(page), control=control, question=question)

    async def attach(self, window: QuizWindow) -> None:
        context = window._context
        if not context or not window._cmid:
            raise ValueError("Сначала открой карточку теста")
        self.window, self.cmid = window, window._cmid
        for item in window.network(200):
            self.record("network", **item)
        window.on_network = lambda item: self.record("network", **item)
        await context.expose_binding("sdoQuizAction", self._action)
        scope = {"origin": config.BASE_URL, "cmid": self.cmid}
        await context.add_init_script(script=f"({_LISTEN})({json.dumps(scope)})")
        for page in window._pages():
            if _stage(page):
                await page.evaluate(_LISTEN, scope)
        self.record("attached", cmid=self.cmid, reader=window._syncshare)

    async def tick(self) -> None:
        pages = self.window._pages()
        in_quiz = [p for p in pages if _stage(p) in {"attempt", "summary", "review"}]
        for page in in_quiz or pages:
            stage = _stage(page)
            if not stage or (stage == "view" and _number(page, "id") != self.cmid):
                continue
            url = page.url
            try:
                async with asyncio.timeout(2):
                    data = await page.evaluate(_SNAPSHOT, self.cmid)
            except (BrowserError, TimeoutError):  # Закрыто окно или идёт переход между страницами.
                continue
            if data is None or url != page.url:
                continue
            timer = data.pop("time_left", "")
            state = {
                "stage": stage,
                "attempt_id": _number(page, "attempt"),
                "page": _number(page, "page") or 0,
                **data,
            }
            if self._states.get(page) != state:
                self._states[page] = state
                self.record("snapshot", time_left=timer, **state)


async def observe(cmid: int) -> None:
    trace = QuizTrace(config.STATE_DIR / "quiz-diagnostics")
    window = QuizWindow(headless=False)
    try:
        state = await window.open(cmid)
        if state["stage"] != "view":
            raise ValueError("Ожидалась карточка теста")
        await trace.attach(window)
        await trace.tick()
        print(f"Готово. Журнал {trace.path}", flush=True)
        while window._pages():
            await asyncio.sleep(0.5)
            await trace.tick()
    finally:
        trace.record("closed")
        await window.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cmid", type=int)
    asyncio.run(observe(parser.parse_args().cmid))
