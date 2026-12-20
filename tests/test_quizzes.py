"""Карточки попыток Moodle и ссылки на доступный просмотр."""

import pytest
from bs4 import BeautifulSoup

from mirea_sdo_mcp.client import absolute
from mirea_sdo_mcp.moodle import quizzes


def test_index_link_resolves_relative_to_quiz_directory(soup):
    rows = quizzes.parse_index(soup("quiz_index"), 18555)
    assert rows[0]["url"] == absolute("/mod/quiz/view.php?id=930995")


def test_view_reads_attempt_cards_without_hidden_form_values():
    page = BeautifulSoup(
        """
    <div role="main">
      <form action="/mod/quiz/startattempt.php"><button>Пройти тест заново</button></form>
      <div class="card">
        <h4 class="card-title">Попытка 1</h4>
        <table class="quizreviewsummary">
          <tr><th>Состояние</th><td>Завершены</td></tr>
          <tr><th>Баллы</th><td>18,60/20,00</td></tr>
        </table>
        <form action="/mod/quiz/review.php" method="post">
          <input type="hidden" name="sesskey" value="secret">
          <input name="attempt" type="hidden" value="31">
          <button>Просмотр</button>
        </form>
      </div>
      <div class="card">
        <h4 class="card-title">Попытка 2</h4>
        <table class="quizreviewsummary"><tr><th>Состояние</th><td>Завершены</td></tr></table>
      </div>
    </div>""",
        "lxml",
    )
    view = quizzes.parse_view(page)
    assert view["attempt_button"] == "Пройти тест заново"
    assert view["attempts"][0] == {
        "title": "Попытка 1",
        "details": {"Состояние": "Завершены", "Баллы": "18,60/20,00"},
        "review_attempt_id": 31,
    }
    assert view["attempts"][1]["review_attempt_id"] is None
    assert "secret" not in str(view)


@pytest.mark.parametrize(
    "body",
    [
        '<div role="main"><form action="/course/view.php"><button>К курсу</button></form></div>',
        '<div role="main"><form action="/mod/quiz/startattempt.php"><button disabled>Нет</button></form></div>',
        '<div role="main"><form id="mod_quiz_preflight_form" action="/mod/quiz/startattempt.php"><button>Да</button></form></div>',
    ],
)
def test_closed_or_preflight_only_does_not_offer_start(body: str):
    data = quizzes.parse_view(BeautifulSoup(body, "lxml"))
    assert data["attempt_button"] is None
    assert data["attempts"] == []


def test_legacy_attempts_table_still_available():
    soup = BeautifulSoup(
        """
    <div role="main"><table><tr><th>Попытка</th><th>Оценка</th></tr>
    <tr><td>1</td><td>3</td></tr></table></div>""",
        "lxml",
    )
    assert quizzes.parse_view(soup)["attempts_table"] == [["Попытка", "Оценка"], ["1", "3"]]


async def test_quiz_scoped_to_one_course_only(soup):
    from unittest.mock import AsyncMock, call

    from mirea_sdo_mcp.client import SdoError

    client = AsyncMock()
    client.get_html.side_effect = [
        soup("quiz_index"),
        BeautifulSoup('<div role="main">Условия</div>', "lxml"),
        soup("quiz_index"),
    ]
    card = await quizzes.get_quiz(client, 930995, course_id=18555)
    assert card["course_id"] == 18555 and card["text"] == "Условия"
    with pytest.raises(SdoError, match="курсе"):
        await quizzes.get_quiz(client, 123, course_id=18555)
    assert client.get_html.await_args_list == [
        call("/mod/quiz/index.php?id=18555"),
        call("/mod/quiz/view.php?id=930995"),
        call("/mod/quiz/index.php?id=18555"),
    ]
    client.rpc.assert_not_called()
