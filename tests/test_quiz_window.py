"""Полный цикл в настоящем Firefox на локальных страницах без доступа к СДО."""

import json
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import async_playwright

from mirea_sdo_mcp import config
from mirea_sdo_mcp.client import SdoError
from mirea_sdo_mcp.moodle import quiz_window

VIEW = """
<div class="quizstartbuttondiv">
<form action="/mod/quiz/startattempt.php" onsubmit="pre.hidden=false;return false">
<button type="submit">Начать</button></form></div>
<div hidden id="pre"><form id="mod_quiz_preflight_form" action="/mod/quiz/startattempt.php"
 target="_blank" method="post">
<input type="hidden" name="sesskey" value="secret">
<input type="submit" name="submitbutton" value="Начать попытку">
</form></div>
<form action="/mod/quiz/review.php" target="_blank">
<input type="hidden" name="attempt" value="13"><button>Просмотр</button></form>
"""
ATTEMPT = """
<div id="quiz-time-left">0:28:00</div>
<form id="responseform" method="post" action="/mod/quiz/processattempt.php">
<input type="hidden" name="attempt" value="42">
<input type="hidden" name="sesskey" value="secret">
<div id="question-88-5" class="que multichoice">
 <span class="qno">1</span><div class="qtext">Выбор</div>
 <div class="answer">
  <div><input type="radio" name="r" value="0"><label>Один</label></div>
  <div><input type="radio" name="r" value="1"><label>Два</label></div>
 </div>
</div>
<div id="question-88-1" class="que shortanswer">
 <span class="qno">2</span><div class="qtext">Текст</div>
 <span class="answer"><input name="txt" type="text"></span>
</div>
<div id="question-88-4" class="que match">
 <span class="qno">3</span><div class="qtext">Пары</div>
 <table class="answer"><tr><td class="text">А</td><td><select name="pair">
 <option value="0">Выберите...</option><option value="6">Б</option><option value="9">В</option>
 </select></td></tr></table>
</div>
<div id="question-88-2" class="que ordering">
 <span class="qno">4</span><div class="qtext">Порядок</div>
 <div class="answer ordering"><ul class="sortablelist">
 <li><div data-itemcontent>Два</div></li>
 <li><div data-itemcontent>Один</div><button type="button" data-action="move-backward"
 onclick="let li=this.closest('li');li.previousElementSibling.before(li)">Вверх</button></li>
 </ul></div>
</div>
<div id="question-88-6" class="que multichoice">
 <span class="qno">5</span><div class="qtext">Несколько</div>
 <div class="answer"><div><input type="checkbox" checked name="a">А</div>
 <div><input type="checkbox" name="b">Б</div></div>
</div>
<input type="submit" id="mod_quiz-next-nav" name="next" value="Закончить попытку">
</form>
<script>fetch('/mod/quiz/autosave.ajax.php?sesskey=secret',{method:'POST',body:'private'});</script>
"""
SUMMARY = """
<table class="quizsummaryofattempt"><tr><th>Вопрос</th><th>Статус</th></tr>
<tr class="quizsummary5 answersaved"><td>1</td><td>Ответ сохранён</td></tr></table>
<form action="/mod/quiz/attempt.php"><input type="hidden" name="attempt" value="42">
<button>Вернуться к попытке</button></form>
<form id="frm-finishattempt" action="/mod/quiz/processattempt.php" method="post">
<input type="hidden" name="attempt" value="42">
<input type="hidden" name="finishattempt" value="1">
<button type="button" onclick="document.querySelector('.modal').hidden=false">Отправить</button>
</form>
<div hidden class="modal"><button data-action="save"
 onclick="document.getElementById('frm-finishattempt').submit()">Подтверждаю</button></div>
"""
REVIEW = """
<div class="que shortanswer" id="question-33-1"><span class="qno">1</span>
<div class="grade">Баллов 1</div><div class="qtext">Файл</div>
<div class="answer"><input type="text" readonly value="go.mod"></div></div>
"""


@pytest.fixture
def local_quiz(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[dict[str, list[str]]]]:
    posts: list[dict[str, list[str]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            name = urlsplit(self.path).path.split("/")[-1]
            body = {
                "view.php": VIEW,
                "attempt.php": ATTEMPT,
                "summary.php": SUMMARY,
                "review.php": REVIEW,
            }.get(name, "")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                f'<body class="cmid-7"><main role="main">{body}</main></body>'.encode()
            )

        def do_POST(self) -> None:
            fields = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            if "autosave" in self.path:
                self.send_response(204)
                self.end_headers()
                return
            posts.append(fields)
            dest = (
                "attempt"
                if "startattempt" in self.path
                else ("review" if "finishattempt" in fields else "summary")
            )
            self.send_response(303)
            self.send_header("Location", f"/mod/quiz/{dest}.php?attempt=42")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    monkeypatch.setattr(config, "BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(config, "ENV_SESSION", "fake-moodle-session")
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield posts
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


@pytest.fixture
async def window(local_quiz):
    async with async_playwright() as pw:
        if not Path(pw.firefox.executable_path).exists():
            pytest.skip("Для проверки браузера нужен playwright install firefox")
    quiz = quiz_window.QuizWindow(headless=True)
    try:
        yield quiz
    finally:
        await quiz.close()


async def test_inline_answers_and_drag_reordering(window, local_quiz):
    await window.start(7, confirm=True)
    page = window._page()
    await page.locator("#responseform").evaluate("""form => {
        form.insertAdjacentHTML('beforeend', `
        <div class="que gapselect" id="question-88-9"><div class="formulation">
          <div class="qtext">A <select name="first"><option></option><option>one</option>
          <option>two</option></select> B <select name="last"><option></option>
          <option>three</option></select></div>
        </div></div>
        <div class="que multianswer" id="question-88-10"><div class="formulation">
          <select name="choose"><option></option><option>four</option></select>
          <input type="text" name="typed"><input type="hidden" name="silent" value="hidden">
        </div></div>
        <div class="que ddwtos" id="question-88-11"><div class="formulation">
          <style>.ddwtos span { display:inline-block; padding: 8px; user-select:none }
              .ddwtos span[hidden] { display:none }</style>
          <span class="drop group1 place1">First</span>
          <span class="drop group1 place2">Last</span>
          <div id="homes">
            <span class="draghome dragplaceholder group1 choice1">A</span>
            <span class="draghome group1 choice1 unplaced">A</span>
            <span class="draghome group1 choice2 unplaced">B</span>
            <span class="draghome group2 choice1 unplaced">C</span>
          </div>
        </div></div>`);
        let word;
        form.addEventListener("mousedown", e => {
            word = e.target.closest(".unplaced");
            if (word) e.preventDefault();
        });
        form.querySelectorAll(".drop").forEach((drop, i) => {
            drop.addEventListener("mouseup", () => {
                if (!word) return;
                const placed = word;
                placed.classList.remove("unplaced");
                placed.classList.add("placed", "inplace"+(i+1), "beingdragged");
                setTimeout(() => {
                    drop.hidden = true;
                    drop.after(placed);
                    placed.classList.remove("beingdragged");
                }, 35);
            });
        });
    }""")
    gap, cloze, drag = "question-88-9", "question-88-10", "question-88-11"
    for bad in [
        {gap: [1, 2]},
        {cloze: [1, 2]},
        {cloze: ["1", "x"]},
        {drag: [1, 1]},
        {drag: [1, 3]},
        {drag: [1]},
    ]:
        with pytest.raises(SdoError):
            await window.answer(42, bad)
    valid = {gap: [2, 1], cloze: [1, "007"], drag: [2, 1]}
    state = await window.answer(42, valid)
    before = state["questions"][-3:]
    assert [q["kind"] for q in before] == ["gapselect", "cloze", "ddwtos"]
    assert before[2]["options"] == ["A", "B", "C"]
    assert before[1]["rows"][1]["options"] is None
    assert [q["answer"] for q in before] == list(valid.values())
    summary = await window.navigate(42, "next")
    assert summary["answer_preview"][-1]["answer"] == [2, 1]
    assert local_quiz[-1]["typed"] == ["007"]


async def test_review_uses_only_available_button_and_never_starts(window, local_quiz):
    with pytest.raises(SdoError):
        await window.open(7, review_attempt_id=123)
    state = await window.open(7, review_attempt_id=13)
    assert state["stage"] == "review"
    assert state["questions"][0]["answer"] == "go.mod"
    assert state["questions"][0]["grade"] == "Баллов 1"
    with pytest.raises(SdoError):
        await window.answer(13, {"question-33-1": "edit"})
    assert not local_quiz


async def test_popup_answers_pause_and_separate_submission(window, local_quiz):
    assert (await window.open(7))["stage"] == "view"
    with pytest.raises(SdoError):
        await window.start(7, confirm=False)
    assert not local_quiz
    state = await window.start(7, confirm=True)
    assert len(local_quiz) == 1
    assert state["attempt_id"] == 42 and state["stage"] == "attempt"
    assert state["time_left"] == "0:28:00"
    assert "secret" not in str(state)
    assert state["questions"][0]["options"] == ["Один", "Два"]
    assert state["questions"][2]["rows"] == [{"label": "А", "options": ["Б", "В"]}]
    with pytest.raises(SdoError):
        await window.start(7, confirm=True)
    with pytest.raises(SdoError):
        await window.open(8)
    with pytest.raises(SdoError):
        await window.answer(41, {"question-88-1": "wrong"})
    with pytest.raises(SdoError):
        await window.answer(42, {"question-88-1": "partial", "question-88-5": [3]})
    assert (await window.state())["questions"][1]["answer"] == ""
    answers = {
        "question-88-1": "test",
        "question-88-5": [2],
        "question-88-4": [2],
        "question-88-6": [2],
        "question-88-2": [2, 1],
    }
    state = await window.answer(42, answers)
    assert state["questions"][3]["options"] == ["Один", "Два"]
    assert state["questions"][4]["answer"] == [2]
    with pytest.raises(SdoError):
        await window.submit(42, confirm=True)
    summary = await window.navigate(42, "next")
    assert summary["stage"] == "summary" and "Ответ сохранён" in str(summary["summary"])
    assert len(local_quiz) == 2
    assert local_quiz[-1]["txt"] == ["test"] and local_quiz[-1]["r"] == ["1"]
    assert local_quiz[-1]["pair"] == ["9"] and "a" not in local_quiz[-1]
    with pytest.raises(SdoError):
        await window.submit(42, confirm=False)
    with pytest.raises(SdoError):
        await window.submit(41, confirm=True)
    with pytest.raises(SdoError):
        await window.navigate(42, "next")
    assert len(local_quiz) == 2
    requests = window.network()
    assert any(
        r["path"].endswith("autosave.ajax.php") and r["method"] == "POST" and r["status"] == 204
        for r in requests
    )
    assert not any(
        word in json.dumps(requests) for word in ("secret", "private", "sesskey", "fake-moodle")
    )
    result = await window.submit(42, confirm=True)
    assert result["stage"] == "review"
    assert len(local_quiz) == 3 and local_quiz[-1]["finishattempt"] == ["1"]
    with pytest.raises(SdoError):
        await window.submit(42, confirm=True)
    assert len(local_quiz) == 3


async def test_mcp_keeps_window_across_calls_and_stops_for_review(window, local_quiz, monkeypatch):
    from mcp.client import Client

    from mirea_sdo_mcp import server

    monkeypatch.setattr(server, "quiz", window)
    monkeypatch.setattr(config, "UPDATE_CHECK_ENABLED", False)
    async with Client(server.mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert tools["get_quiz_state"].annotations.read_only_hint
        assert tools["start_quiz_attempt"].annotations.destructive_hint
        assert tools["submit_quiz_attempt"].annotations.destructive_hint
        assert not tools["answer_quiz_questions"].annotations.read_only_hint

        async def call(name, **args):
            result = await client.call_tool(name, args)
            assert not result.is_error, result.content
            return result.structured_content

        assert (await call("start_quiz_attempt", cmid=7))["error"] == "sdo_error"
        assert not local_quiz
        state = await call("start_quiz_attempt", cmid=7, confirm=True)
        assert state["attempt_id"] == 42
        assert (await call("get_quiz_state"))["stage"] == "attempt"
        answers = {"question-88-1": "abc", "question-88-5": [1]}
        await call("answer_quiz_questions", attempt_id=42, answers=answers)
        summary = await call("navigate_quiz", attempt_id=42, direction="next")
        assert summary["stage"] == "summary"
        assert summary["answer_preview"][1]["answer"] == "abc"
        assert (await call("get_quiz_network"))["count"] > 0
        assert (await call("submit_quiz_attempt", attempt_id=42))["error"] == "sdo_error"
        assert len(local_quiz) == 2
        assert (await call("navigate_quiz", attempt_id=42, direction="return"))[
            "stage"
        ] == "attempt"
        await call("navigate_quiz", attempt_id=42, direction="next")
        assert (await call("submit_quiz_attempt", attempt_id=42, confirm=True))["stage"] == "review"
        assert len(local_quiz) == 4


async def test_summary_cannot_submit_if_page_attempt_changed_after_snapshot(window, local_quiz):
    await window.start(7, confirm=True)
    await window.navigate(42, "next")
    page = window._page()
    await page.locator("#frm-finishattempt input[name=attempt]").evaluate("e => e.value='77'")
    with pytest.raises(SdoError):
        await window.submit(42, confirm=True)
    assert len(local_quiz) == 2


async def test_navigation_cannot_submit_or_send_another_form(window, local_quiz):
    await window.start(7, confirm=True)
    page = window._page()
    await page.locator("#responseform").evaluate("""form => {
        const input = document.createElement('input');
        input.type = 'hidden';
        input.name = 'finishattempt';
        input.value = '1';
        form.append(input);
    }""")
    with pytest.raises(SdoError):
        await window.navigate(42, "next")
    assert len(local_quiz) == 1
    await page.locator("#responseform").evaluate("""form => {
        form.querySelector('[name=finishattempt]').remove();
        form.querySelector('[name=attempt]').value = '99';
    }""")
    with pytest.raises(SdoError):
        await window.answer(42, {"question-88-1": "abc"})
    assert len(local_quiz) == 1


async def test_active_popup_wins_over_extra_tab(window, local_quiz):
    await window.start(7, confirm=True)
    other = await window._page().context.new_page()
    await other.goto(f"{config.BASE_URL}/mod/quiz/view.php?id=7")
    assert (await window.state())["stage"] == "attempt"
    with pytest.raises(SdoError):
        await window.start(7, confirm=True)
    assert len(local_quiz) == 1


async def test_summary_is_scoped_to_attempt(window, local_quiz):
    await window.start(7, confirm=True)
    await window.answer(42, {"question-88-1": "old"})
    first = await window.navigate(42, "next")
    assert first["answer_preview"]
    await window._page().goto(f"{config.BASE_URL}/mod/quiz/summary.php?attempt=99")
    assert not (await window.state())["answer_preview"]


async def test_default_mcp_logout_forgets_quiz_window(window, monkeypatch, tmp_path):
    from mirea_sdo_mcp import server

    monkeypatch.setattr(server, "quiz", window)
    monkeypatch.setattr(config, "UPDATE_CHECK_ENABLED", False)
    monkeypatch.setattr(config, "SESSION_FILE", tmp_path / "no-real-session")
    await window.open(7)
    assert window.network()
    await server.sdo_logout()
    assert window.network() == []
    with pytest.raises(SdoError):
        await window.state()


async def test_moodle_verdict_keeps_points_separate_from_published_key(window):
    await window.open(7, review_attempt_id=13)
    page = window._page()
    await page.locator(".que").evaluate("""q => {
        q.querySelector('.grade').textContent = 'Баллов: 1,00 из 1,00';
    }""")
    question = (await window.state())["questions"][0]
    assert question["moodle"]["credit"] == "full"
    assert question["moodle"]["verdict"] == "unknown"
    assert not question["moodle"]["right_answer"]
    await page.locator(".que").evaluate("""q => {
        q.classList.add('partiallycorrect');
        q.querySelector('.grade').textContent = 'Баллов: 0,60 из 1,00';
        q.insertAdjacentHTML('beforeend', '<div class="outcome"><div class="rightanswer">Ответ: Б</div></div>');
    }""")
    question = (await window.state())["questions"][0]
    assert question["moodle"]["credit"] == "partial"
    assert question["moodle"]["verdict"] == "partially_correct"
    assert question["moodle"]["right_answer"] == "Ответ: Б"
    await page.locator(".que").evaluate("""q => {
        q.className='que shortanswer incorrect';
        q.querySelector('.grade').textContent = 'Баллов: 0,00 из 1,00';
    }""")
    question = (await window.state())["questions"][0]
    assert question["moodle"]["credit"] == "zero"
    assert question["moodle"]["verdict"] == "incorrect"


async def test_syncshare_menus_in_popup_without_real_extension_or_outbound_requests(
    window, tmp_path, monkeypatch, local_quiz
):
    # Временный пустой профиль и вымышленные меню. Ни один вопрос не покидает localhost.
    addon = tmp_path / "addon"
    addon.mkdir()
    for item in quiz_window.syncshare._ADDON.iterdir():
        (addon / item.name).write_text(
            item.read_text().replace("https://online-edu.mirea.ru", "http://127.0.0.1")
        )
    monkeypatch.setattr(quiz_window.syncshare, "_ADDON", addon)
    monkeypatch.setattr(quiz_window.syncshare, "profile_dir", lambda: tmp_path / "profile")
    state = await window.start(7, confirm=True)
    assert state["syncshare"] == "no_hints"
    page = window._page()
    await page.evaluate("""() => {
        const root = document.body.attachShadow({mode:'closed'});
        root.append(document.createElement('slot'));
        function create(host, percent, rows) {
            const iconRoot = host.attachShadow({mode:'closed'});
            iconRoot.innerHTML = '<slot></slot><span class="icon" style="cursor:pointer"><svg></svg></span>';
            const menu = document.createElement('ul');
            menu.hidden = true;
            menu.className = "syncshare-cm";
            root.append(menu);
            const item = (label, metric, color) =>
                '<li class="menu-item"><span class="item-label">'+label+'</span><div class="postfix">'+
                '<span class="content" style="color:'+color+'">'+metric+'</span></div></li>';
            menu.innerHTML =
                '<li class="menu-item"><span class="item-label">Статистика</span><ul class="sub-menu">'+
                rows.map(row=>item(...row)).join("")+'</ul></li>'+
                '<li class="menu-item"><span class="item-label">Рекомендации</span><ul class="sub-menu">'+
                item('Один',percent+'%', '#5D616C')+'</ul></li>';
            iconRoot.querySelector('span').onclick=()=> {
                window.wandCount = (window.wandCount || 0) + 1;
                for (const other of root.querySelectorAll('ul.syncshare-cm')) other.hidden=true;
                menu.hidden=false;
            };
            window.addEventListener('scroll',()=>menu.hidden=true);
            menu.onclick=()=>document.querySelector('[name=txt]').value='accidental autofill';
        }
        create(document.querySelector('.shortanswer .answer'), 75, [['Код', 5,'#FA9A0F']]);
        create(document.querySelector('.multichoice .answer'), 90, [
            ['Один', 97,'#F93A5B'], ['Два',3,'#27993A'],['Пропуск',1,'#5D616C']
        ]);
        create(document.querySelector('.match td.text').appendChild(document.createElement('span')), 80, [['Б',6,'#27993A']]);
    }""")
    from mirea_sdo_mcp.moodle.quiz_trace import QuizTrace

    trace = QuizTrace(tmp_path)
    await trace.attach(window)
    await trace.tick()
    snapshot = json.loads(trace.path.read_text().splitlines()[-1])
    assert snapshot["syncshare"] == {"widgets": 3, "visible": []}
    assert not await page.evaluate("window.wandCount")
    assert snapshot["controls"]["move-backward"] == 1
    state = await window.state()
    assert state["syncshare"] == "available"
    first, second, third = state["questions"][:3]
    menu = first["syncshare"][0]
    assert menu["statistics"] == [
        {"label": "Один", "count": 97, "verdict": "incorrect"},
        {"label": "Два", "count": 3, "verdict": "correct"},
        {"label": "Пропуск", "count": 1, "verdict": "unknown"},
    ]
    assert menu["suggestions"] == [
        {"label": "Один", "confidence_percent": 90, "verdict": "unknown"}
    ]
    assert first["moodle"]["verdict"] == "unknown"
    assert second["syncshare"][0]["statistics"][0]["verdict"] == "partially_correct"
    assert third["syncshare"][0]["row"] == 1
    assert (await window.state())["questions"][1]["answer"] == ""
    assert len(local_quiz) == 1
    updated = await window.answer(42, {"question-88-5": [2], "question-88-1": "ok"})
    assert updated["questions"][1]["answer"] == "ok"
    assert (await window.navigate(42, "next"))["stage"] == "summary"
    assert len(local_quiz) == 2


def test_syncshare_requires_dedicated_profile_and_mirea(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "STATE_DIR", tmp_path)
    monkeypatch.setattr(config, "BASE_URL", "https://online-edu.mirea.ru")
    assert quiz_window.syncshare.profile_dir() is None
    profile = tmp_path / "quiz-firefox"
    (profile / "extensions").mkdir(parents=True)
    (profile / "extensions" / "syncshare@naloaty.me.xpi").touch()
    assert quiz_window.syncshare.profile_dir() == profile
    monkeypatch.setattr(config, "BASE_URL", "https://other.invalid")
    assert quiz_window.syncshare.profile_dir() is None


async def test_syncshare_failure_does_not_prevent_answering(window, tmp_path, monkeypatch):
    monkeypatch.setattr(quiz_window.syncshare, "profile_dir", lambda: tmp_path)
    monkeypatch.setattr(quiz_window.syncshare, "_ADDON", tmp_path / "missing")
    state = await window.start(7, confirm=True)
    assert state["syncshare"] == "unavailable"
    assert (await window.answer(42, {"question-88-1": "ok"}))["questions"][1]["answer"] == "ok"


async def test_passive_trace_follows_popup_and_filters_private_fields(
    window, local_quiz, tmp_path
):
    from mirea_sdo_mcp.moodle.quiz_trace import QuizTrace

    await window.open(7)
    trace = QuizTrace(tmp_path)
    await trace.attach(window)
    await trace.tick()
    assert not local_quiz
    page = window._page()
    await page.locator(".quizstartbuttondiv button").click()
    await page.locator("#mod_quiz_preflight_form input[type=submit]").click()
    popup = await window._wait({"attempt"})
    await trace.tick()
    await popup.locator("input[name=r]").last.check()
    await popup.locator("input[name=txt]").fill("go.mod")
    await popup.locator("input[name=txt]").blur()
    await popup.locator("button[data-action]").click()
    await trace.tick()
    await trace.tick()
    assert len(local_quiz) == 1
    await popup.locator("#mod_quiz-next-nav").click()
    await window._wait({"summary"})
    await trace.tick()
    await popup.goto(f"{config.BASE_URL}/mod/quiz/view.php?id=99")
    await popup.evaluate(
        "document.body.innerHTML='<div class=que><b class=qtext>private</b></div>'"
    )
    await trace.tick()
    assert len(local_quiz) == 2

    raw = trace.path.read_text()
    assert trace.path.stat().st_mode & 0o077 == 0
    assert all(
        x not in raw for x in ("secret", "private", "sesskey", "fake-moodle-session")
    )
    events = [json.loads(line) for line in raw.splitlines()]
    assert any(
        e.get("event") == "change" and e.get("question") == "question-88-5"
        for e in events
    )
    states = [e for e in events if e["event"] == "snapshot"]
    assert [s["stage"] for s in states] == ["view", "attempt", "attempt", "summary"]
    questions = states[2]["questions"]
    assert questions[0]["answer"] == [2] and questions[1]["answer"] == "go.mod"
    assert questions[3]["options"] == ["Один", "Два"]
    assert any(
        e.get("path") == "/mod/quiz/autosave.ajax.php" and e.get("status") == 204
        for e in events
    )
    assert any(
        e.get("path") == "/mod/quiz/processattempt.php" and e.get("status") == 303
        for e in events
    )


async def test_real_moodle_form_actions_with_cmid_on_summary(window, local_quiz):
    await window.start(7, confirm=True)
    await window._page().locator("#responseform").evaluate("f=>f.action+='?cmid=7'")
    assert (await window.navigate(42, "next"))["stage"] == "summary"
    form = window._page().locator("#frm-finishattempt")
    await form.evaluate("f=>f.action+='?cmid=7'")
    with pytest.raises(SdoError):
        await window.submit(42)
    assert len(local_quiz) == 2
    assert (await window.submit(42, confirm=True))["stage"] == "review"
    assert len(local_quiz) == 3


async def test_quiz_trace_skip_background_view(window, tmp_path, monkeypatch):
    from mirea_sdo_mcp.moodle.quiz_trace import QuizTrace

    await window.open(7)
    view = window._page()
    trace = QuizTrace(tmp_path)
    await trace.attach(window)
    await window.start(7, confirm=True)

    async def blocked(*args):
        raise AssertionError("an open popup can block its parent")

    monkeypatch.setattr(view, "evaluate", blocked)
    await trace.tick()
    assert json.loads(trace.path.read_text().splitlines()[-1])["stage"] == "attempt"


async def test_syncshare_api_is_explicit_and_never_opens_attempt(window, monkeypatch, local_quiz):
    calls = []

    async def api(page, questions, cmid, attempt, user):
        calls.append((cmid, attempt, user))
        return "available"

    monkeypatch.setattr(quiz_window.syncshare_api, "enrich", api)
    await window.open(7, review_attempt_id=13)
    assert (await window.state(use_syncshare_api=True))["syncshare"] == "disabled"
    window._syncshare = True
    window._user_id = 123
    assert (await window.state())["syncshare"] == "not_requested"
    assert not calls
    assert (await window.state(use_syncshare_api=True))["syncshare"] == "available"
    assert calls == [(7, 13, 123)]
    assert not local_quiz


async def test_quiz_preflight_in_separate_window(window, local_quiz):
    import asyncio

    await window.open(7)
    page = window._page()
    await page.context.route(
        "**/mod/quiz/startattempt.php?cmid=7",
        lambda route: route.fulfill(
            content_type="text/html",
            body="""<body class="cmid-7"><form id="mod_quiz_preflight_form" method="post"
                    action="/mod/quiz/startattempt.php">
                    <input type="hidden" name="cmid" value="7">
                    <input type="submit" name="submitbutton" value="Begin"></form></body>""",
        ),
    )
    await page.evaluate("""() => {
        document.querySelector('#mod_quiz_preflight_form').onsubmit = e => {
            e.preventDefault();
            window.open('/mod/quiz/startattempt.php?cmid=7', '_blank');
        };
    }""")
    state = await asyncio.wait_for(window.start(7, confirm=True), timeout=6)
    assert state["stage"] == "attempt"
    assert len(local_quiz) == 1


async def test_mcp_question_picture_is_limited_to_current_question(window, local_quiz, monkeypatch):
    from mcp.client import Client

    from mirea_sdo_mcp import server

    monkeypatch.setattr(server, "quiz", window)
    monkeypatch.setattr(config, "UPDATE_CHECK_ENABLED", False)
    async with Client(server.mcp) as client:
        await window.start(7, confirm=True)
        page = window._page()
        await page.locator("#question-88-5 .qtext").evaluate(
            """el => el.innerHTML = '<img alt="схема" width=30 height=30>'
                + '<img alt="скрыто" hidden><math><mi>x</mi></math>'"""
        )
        q = (await window.state())["questions"][0]
        assert q["illustrations"] == ["схема"]
        assert q["has_math"] is True
        args = {"attempt_id": 42, "question_id": q["id"]}
        shot = await client.call_tool("get_quiz_question_image", args)
        assert not shot.is_error and shot.content[0].type == "image"
        assert shot.content[0].mime_type == "image/png"
        for change in ({"attempt_id": 43}, {"question_id": "question-88-5,body"},
                       {"question_id": "question-88-101"}):
            result = await client.call_tool("get_quiz_question_image", args | change)
            assert all(i.type != "image" for i in result.content)
        assert len(local_quiz) == 1
        await window.navigate(42, "next")
        result = await client.call_tool("get_quiz_question_image", args)
        assert all(i.type != "image" for i in result.content)
