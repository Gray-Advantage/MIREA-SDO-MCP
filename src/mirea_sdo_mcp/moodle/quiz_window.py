"""Сеанс Firefox для одного теста. Все переходы и отправки выполняет Moodle."""

from __future__ import annotations

import asyncio
import os
import re
from collections import deque
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import (
    BrowserContext,
    Page,
    Playwright,
    Request,
    Response,
    async_playwright,
)

from .. import auth, config
from ..client import SdoError
from . import quiz_answers, syncshare, syncshare_api

Direction = Literal["next", "previous", "return"]
_ACTIVE = {"attempt", "summary"}
_START = '.quizstartbuttondiv form[action$="/startattempt.php"] [type="submit"]'
_PREFLIGHT = '#mod_quiz_preflight_form [name="submitbutton"]'
_FINISH = 'form#frm-finishattempt'
_PAGES = re.compile(r"/mod/quiz/(view|attempt|summary|review)\.php")
_REQUESTS = re.compile(r"/(mod/quiz/[a-z_]+(?:\.ajax)?|lib/ajax/service(?:-nologin)?)\.php")


def _local_path(url: str) -> str:
    parsed = urlsplit(url)
    base = urlsplit(config.BASE_URL)
    if (parsed.scheme, parsed.netloc) != (base.scheme, base.netloc):
        return ""
    return parsed.path


def _stage(page: Page) -> str:
    match = _PAGES.fullmatch(_local_path(page.url))
    return match[1] if match else ""


def _number(page: Page, name: str) -> int | None:
    value = parse_qs(urlsplit(page.url).query).get(name, [""])[0]
    return int(value) if value.isdecimal() else None


class QuizWindow:
    def __init__(self, *, headless: bool | None = None) -> None:
        self.headless = (
            os.environ.get("SDO_QUIZ_HEADLESS", "1").lower() not in {"0", "false", "no"}
            if headless is None else headless
        )
        self._syncshare: bool | None = None
        self._pw: Playwright | None = None
        self._context: BrowserContext | None = None
        self._cmid: int | None = None
        self._user_id: int | None = None
        self._log: deque[dict[str, Any]] = deque(maxlen=200)
        self.on_network: Callable[[dict[str, Any]], None] | None = None
        self._submitted: int | None = None
        self._preview_attempt: int | None = None
        self._preview: dict[str, dict[str, Any]] = {}

    def _record(self, request: Request, status: int | None) -> None:
        path = _local_path(request.url)
        if _REQUESTS.fullmatch(path):
            self._log.append(
                {
                    "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "method": request.method,
                    "path": path,
                    "status": status,
                    "type": request.resource_type,
                }
            )
            if self.on_network:
                self.on_network(self._log[-1])

    def _response(self, response: Response) -> None:
        self._record(response.request, response.status)

    def _failed(self, request: Request) -> None:
        self._record(request, None)

    def network(self, limit: int = 50) -> list[dict[str, Any]]:
        return list(self._log)[-min(max(1, limit), 200) :]

    async def close(self) -> None:
        if self._syncshare is not None:
            self._syncshare = None
            if self._context and self._pages():
                await self._context.clear_cookies()
                await self._context.close()
        if self._pw:
            await self._pw.stop()
        self._pw = self._context = self._cmid = None
        self._user_id = None
        self._log.clear()
        self.on_network = None
        self._preview_attempt = None
        self._preview.clear()

    def _pages(self) -> list[Page]:
        return self._context.pages if self._context else []

    def _page(self) -> Page:
        pages = self._pages()
        if not pages:
            raise SdoError("Нет открытого теста. Используй open_quiz_window.")
        active = [p for p in pages if _stage(p) in _ACTIVE]
        if len(active) > 1:
            raise SdoError("Открыты несколько попыток. Оставь одну в этом окне Firefox.")
        page = active[0] if active else pages[-1]
        if not _stage(page):
            if "/login/" in page.url or "sso.mirea.ru" in page.url:
                raise auth.SessionExpired("Для входа в СДО нужна новая сессия.")
            raise SdoError("Окно вне страницы теста. Проверь Firefox.")
        return page

    async def _wait(self, stages: set[str], attempt_id: int | None = None) -> Page:
        deadline = asyncio.get_running_loop().time() + 15
        while asyncio.get_running_loop().time() < deadline:
            pages = self._pages()
            for page in reversed(pages):
                if _stage(page) not in stages:
                    continue
                if attempt_id is None or _number(page, "attempt") == attempt_id:
                    await page.wait_for_load_state("domcontentloaded")
                    return page
            await asyncio.sleep(0.1)
        raise SdoError(
            "Переход не подтверждён. Проверь Firefox и get_quiz_state перед дальнейшими действиями."
        )

    async def open(self, cmid: int, review_attempt_id: int | None = None) -> dict[str, Any]:
        if any(_stage(p) in _ACTIVE for p in self._pages()):
            raise SdoError("Уже идёт попытка. Используй get_quiz_state.")
        if cmid <= 0:
            raise SdoError("Нужен положительный cmid.")
        session = auth.load_session()
        if session is None:
            raise auth.SessionExpired("Сессия СДО не сохранена.")
        await self.close()
        self._pw = await async_playwright().start()
        if not Path(self._pw.firefox.executable_path).is_file():
            await self.close()
            raise SdoError(
                "Установи Firefox в окружении сервера командой mirea-sdo-mcp --install-firefox."
            )
        profile = syncshare.profile_dir()
        if profile:
            context = await self._pw.firefox.launch_persistent_context(
                profile,
                headless=self.headless,
                no_viewport=True,
                locale="ru-RU",
                args=["--remote-debugging-port=0"],
            )
            self._syncshare = await syncshare.install_reader(profile)
            await context.clear_cookies()
        else:
            browser = await self._pw.firefox.launch(headless=self.headless)
            context = await browser.new_context(no_viewport=True)
        self._context = context
        self._cmid = cmid
        self._user_id = session.user_id
        context.set_default_timeout(5000)
        context.set_default_navigation_timeout(20000)
        await context.add_cookies(
            [
                {
                    "name": config.SESSION_COOKIE,
                    "value": session.cookie,
                    "url": config.BASE_URL,
                }
            ]
        )
        context.on("response", self._response)
        context.on("requestfailed", self._failed)
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto(f"{config.BASE_URL}/mod/quiz/view.php?id={cmid}", wait_until="load")
        self._page()
        if review_attempt_id is not None:
            review = (
                page.locator('form[action$="/review.php"]')
                .filter(has=page.locator(f'input[name=attempt][value="{int(review_attempt_id)}"]'))
                .locator("button:visible")
            )
            if await review.count() != 1:
                raise SdoError("В карточке нет кнопки просмотра этой попытки.")
            await review.click()
            await self._wait({"review"}, review_attempt_id)
        return await self.state()

    async def state(self, *, hints: bool = True, use_syncshare_api: bool = False) -> dict[str, Any]:
        page = self._page()
        stage = _stage(page)
        attempt_id = _number(page, "attempt")
        if self._preview_attempt != attempt_id:
            self._preview.clear()
            self._preview_attempt = attempt_id
        data = await page.evaluate(quiz_answers.SNAPSHOT)
        if self._syncshare is None:
            data["syncshare"] = "disabled"
        elif use_syncshare_api and stage in {"attempt", "review"} and hints:
            data["syncshare"] = await syncshare_api.enrich(
                page, data["questions"], self._cmid or 0, attempt_id or 0, self._user_id or 0
            )
            data["syncshare_source"] = "api"
        elif not self._syncshare:
            data["syncshare"] = "unavailable"
        elif stage == "attempt" and hints:
            data["syncshare"] = await syncshare.enrich(page, data["questions"])
        else:
            data["syncshare"] = "not_requested"
        if stage == "summary":
            data["answer_preview"] = list(self._preview.values())
        if stage == "view":
            data["attempt_button"] = (
                await page.locator(_START).first.inner_text()
                if await page.locator(_START).count()
                else None
            )
        return {
            "stage": stage,
            "cmid": self._cmid,
            "attempt_id": attempt_id,
            "page": _number(page, "page") or 0,
            **data,
        }

    async def question_image(self, attempt_id: int, question_id: str) -> bytes:
        """Снимок только выбранного вопроса на открытой странице."""
        page = self._page()
        if (
            _stage(page) not in {"attempt", "review"}
            or attempt_id <= 0
            or _number(page, "attempt") != attempt_id
            or not re.fullmatch(r"question-\d+-\d+", question_id)
        ):
            raise SdoError("Проверь попытку и ID вопроса через get_quiz_state.")
        root = page.locator(f".que#{question_id}:visible")
        if await root.count() != 1:
            raise SdoError("На текущей странице нет такого вопроса.")
        return await root.screenshot(type="png", animations="disabled")

    async def start(self, cmid: int, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            raise SdoError(
                "Запуск расходует попытку и может включить таймер. Нужна команда пользователя и confirm=true."
            )
        if not self._pages():
            await self.open(cmid)
        page = self._page()
        if _stage(page) != "view" or self._cmid != cmid or _number(page, "id") != cmid:
            raise SdoError(
                "Нужна открытая карточка указанного теста. Сначала проверь get_quiz_state."
            )
        start = page.locator(_START)
        if await start.count() != 1 or not await start.is_enabled():
            raise SdoError("Нет доступной кнопки запуска.")
        await start.click()
        await self._wait_for_attempt(cmid)
        return await self.state()

    async def _wait_for_attempt(self, cmid: int) -> None:
        """Подтверждение времени бывает в карточке, во всплывающем окне или в обоих."""
        seen: set[tuple[Page, str]] = set()
        deadline = asyncio.get_running_loop().time() + 25
        while asyncio.get_running_loop().time() < deadline:
            pages = self._pages()
            if any(_stage(p) in _ACTIVE for p in pages):
                await self._wait(_ACTIVE)
                return
            for candidate in reversed(pages):
                path = _local_path(candidate.url)
                popup = path == "/mod/quiz/startattempt.php"
                if not popup and not (
                    _stage(candidate) == "view" and _number(candidate, "id") == cmid
                ):
                    continue
                if (candidate, path) in seen:
                    break
                button = candidate.locator(_PREFLIGHT)
                if not await button.is_visible():
                    break
                form = candidate.locator("#mod_quiz_preflight_form")
                target = await form.evaluate("f => f.action")
                ids = await form.locator('input[name="cmid"]').evaluate_all(
                    "els => els.map(e => e.value)"
                )
                if (
                    _local_path(target) != "/mod/quiz/startattempt.php"
                    or (ids and ids != [str(cmid)])
                    or (popup and not ids and _number(candidate, "cmid") != cmid)
                    or await form.locator("[formaction]").count()
                ):
                    raise SdoError("Форма подтверждения не соответствует тесту.")
                if await form.locator(
                    "input:visible:not([type=submit]),select:visible,textarea:visible"
                ).count():
                    raise SdoError("Нужна дополнительная проверка в окне Firefox.")
                seen.add((candidate, path))
                await button.click()
                break
            await asyncio.sleep(0.1)
        raise SdoError("Запуск не подтверждён. Проверь get_quiz и get_quiz_network перед повтором.")

    def _attempt(self, attempt_id: int, stage: str) -> Page:
        page = self._page()
        if _stage(page) != stage or attempt_id <= 0 or _number(page, "attempt") != attempt_id:
            raise SdoError("Страница или попытка изменилась. Перечитай get_quiz_state.")
        return page

    async def _check_form(self, page: Page, attempt_id: int, *, final: bool) -> None:
        form = page.locator(_FINISH if final else "form#responseform")
        if await form.count() != 1:
            raise SdoError("Форма попытки не найдена.")
        action = await form.evaluate("form => form.action")
        url = urlsplit(action)
        flags = parse_qs(url.query, keep_blank_values=True)
        if (
            _local_path(action) != "/mod/quiz/processattempt.php"
            or ("cmid" in flags and flags["cmid"] != [str(self._cmid)])
            or "finishattempt" in flags
            or "timeup" in flags
            or await form.locator("input[name=attempt]").count() != 1
            or await form.locator("input[name=attempt]").input_value() != str(attempt_id)
            or await form.locator('input[name=timeup]:not([value="0"])').count()
            or await form.locator("[formaction]").count()
        ):
            raise SdoError("Форма не соответствует текущей попытке.")
        finish = form.locator("input[name=finishattempt]")
        if await finish.count() != int(final) or (final and await finish.input_value() != "1"):
            raise SdoError("Переход между страницами и сдача требуют разных форм.")

    async def answer(
        self, attempt_id: int, answers: Mapping[str, quiz_answers.Answer]
    ) -> dict[str, Any]:
        page = self._attempt(attempt_id, "attempt")
        await self._check_form(page, attempt_id, final=False)
        questions = (await self.state(hints=False))["questions"]
        quiz_answers.validate(questions, answers)
        for question in questions:
            key = question["id"]
            if key in answers:
                self._attempt(attempt_id, "attempt")
                await quiz_answers.fill(page, question, answers[key])
        self._attempt(attempt_id, "attempt")
        result = await self.state()
        updated = {q["id"]: q for q in result["questions"]}
        for q in questions:
            if q["id"] in answers:
                quiz_answers.verify(q, updated.get(q["id"], {}), answers[q["id"]])
        return result

    async def navigate(self, attempt_id: int, direction: Direction) -> dict[str, Any]:
        page = self._attempt(attempt_id, "summary" if direction == "return" else "attempt")
        selector = {
            "next": "#responseform #mod_quiz-next-nav",
            "previous": "#responseform #mod_quiz-prev-nav",
            "return": 'form[action$="/attempt.php"] button',
        }[direction]
        button = page.locator(selector)
        if await button.count() != 1 or not await button.is_visible():
            raise SdoError("Этого перехода нет на странице.")
        if direction != "return":
            await self._check_form(page, attempt_id, final=False)
            for question in (await self.state(hints=False))["questions"]:
                self._preview[question["id"]] = question
        await button.click()
        await self._wait(_ACTIVE, attempt_id)
        return await self.state()

    async def submit(self, attempt_id: int, confirm: bool = False) -> dict[str, Any]:
        if not confirm:
            raise SdoError(
                "После проверки сводки нужно отдельное подтверждение сдачи и confirm=true."
            )
        page = self._attempt(attempt_id, "summary")
        if self._submitted == attempt_id:
            raise SdoError("Сдачу уже запрашивали. Проверь результат в СДО.")
        await self._check_form(page, attempt_id, final=True)
        self._submitted = attempt_id
        await page.locator(_FINISH).locator("button").click()
        if not page.is_closed() and _stage(page) == "summary":
            await page.locator('.modal:visible button[data-action="save"]').click()
        await self._wait({"review"}, attempt_id)
        return await self.state()
