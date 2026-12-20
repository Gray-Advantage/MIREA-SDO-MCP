"""Локальная проверка чтения статистики. Все ответы SyncShare синтетические."""

import httpx
import pytest


def test_question_identities_and_unsupported_types():
    from mirea_sdo_mcp.moodle.syncshare_api import identity

    assert identity({"text": "AB - c!"}, "shortanswer") == str(7 + 31 * (97 + 98 + 99))
    assert identity({"text": "Q", "options": ["a.\nA", "b.\nB"]}, "multichoice") == identity(
        {"text": "q", "options": ["B", "A"]}, "multichoice"
    )
    assert identity({"text": "q", "rows": [{"label": "A"}, {"label": "B"}]}, "match")
    assert identity({"text": "q"}, "ordering") is None


async def test_stats_only_get_question_metadata_and_no_cookie():
    from mirea_sdo_mcp.moodle.syncshare_api import fetch

    def serve(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.host == "syncshare.ru"
        assert request.url.path == "/api/v2/quiz/solution"
        assert request.url.params["questionId"] == "17"
        assert request.url.params["attemptId"] == "99"
        assert "cookie" not in request.headers and "authorization" not in request.headers
        assert "private" not in str(request.url) and not request.content
        return httpx.Response(
            200,
            json=[
                {
                    "submissions": [
                        {"label": "A", "count": 12, "correctness": 0},
                        {"label": "B", "count": 1, "correctness": 2},
                    ],
                    "suggestions": [{"label": "B", "confidence": 0.91, "correctness": 2}],
                }
            ],
        )

    questions = [
        {"id": "q", "text": "private", "kind": "text", "answer": "private"},
        {"id": "u", "text": "test", "kind": "ordering"},
    ]
    metadata = {"q": [17, "shortanswer"], "u": [18, "ordering"]}
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        result = await fetch(client, questions, metadata, 4, 7, 99, 123)
    assert result == "available"
    assert questions[1]["syncshare_status"] == "unsupported"
    group = questions[0]["syncshare"][0]
    assert group["statistics"][0] == {"label": "A", "count": 12, "verdict": "incorrect"}
    assert group["suggestions"][0] == {"label": "B", "confidence_percent": 91, "verdict": "correct"}


@pytest.mark.parametrize("status", [403, 429])
async def test_rejection_stops_batch(status):
    from mirea_sdo_mcp.moodle.syncshare_api import fetch

    seen = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status)

    questions = [{"id": n, "text": "letter", "kind": "text"} for n in ("q", "q2")]
    metadata = {k: [i, "shortanswer"] for i, k in enumerate(("q", "q2"), start=1)}
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        assert await fetch(client, questions, metadata, 4, 7, 99, 123) == "unavailable"
    assert len(seen) == 1
