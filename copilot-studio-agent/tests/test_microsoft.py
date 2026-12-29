import json
from datetime import timedelta

import pytest
from helpers import BOT, ENV, ROOT, START, TRACE, make_config, messages

from copilot_studio_agent import http
from copilot_studio_agent.http import HttpError
from copilot_studio_agent.microsoft import MicrosoftClient


class Response:
    def __init__(self, body, status=200, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self.text = json.dumps(body)
        self._body = body

    def json(self):
        return self._body


class Session:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.answers.pop(0)


TOKEN = Response({"access_token": "token-1", "expires_in": 3600})


def client(*answers):
    session = Session(*answers)
    return MicrosoftClient(make_config().microsoft, session=session), session


def table(columns, *rows):
    names = [{"name": name} for name in columns]
    return Response({"tables": [{"columns": names, "rows": [list(r) for r in rows]}]})


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(http.time, "sleep", lambda _: None)


def test_agents_follow_pages_and_skip_deleted():
    formatted = "_createdby_value@OData.Community.Display.V1.FormattedValue"
    first = {
        "value": [{"botid": BOT.upper(), "name": "HR 新 😀", formatted: "Example User",
                   "createdon": "2026-12-21T15:39:20Z", "publishedon": None}],
        "@odata.nextLink": "https://org.example.com/api/data/v9.2/bots?page=2",
    }
    second = {"value": [{"botid": "x", "name": "gone", "agentsoftdeletedon": "2026-12-22"}]}
    microsoft, session = client(TOKEN, Response(first), Response(second))
    [found] = microsoft.list_agents()
    assert (found.bot_id, found.name, found.created_by) == (BOT, "HR 新 😀", "Example User")
    assert found.last_published_time is None
    assert len(session.calls) == 3


def test_token_is_not_sent_to_another_host():
    page = {"value": [], "@odata.nextLink": "https://org.example.com.evil.test/x"}
    microsoft, session = client(TOKEN, Response(page))
    with pytest.raises(HttpError, match="another host"):
        microsoft.list_agents()
    assert len(session.calls) == 2


def test_expired_token_is_replaced_once():
    renewed = Response({"access_token": "token-2", "expires_in": 3600})
    microsoft, session = client(TOKEN, Response({}, 401), renewed, Response({"value": []}))
    assert microsoft.list_agents() == []
    assert session.calls[-1][2]["headers"]["Authorization"] == "Bearer token-2"


def test_throttling_is_retried():
    busy = Response({}, 429, {"Retry-After": "1"})
    microsoft, _ = client(TOKEN, busy, Response({"value": []}))
    assert microsoft.list_agents() == []


def test_partial_result_is_an_error():
    answer = Response({"tables": [], "error": {"code": "PartialError"}})
    microsoft, _ = client(TOKEN, answer)
    with pytest.raises(HttpError, match="partial"):
        microsoft.changed_traces(START)


def test_changed_traces():
    columns = ("operation_Id", "started", "newest", "span_ids", "has_root",
               "platform_id", "agent_name", "channel", "conversation_id")
    row = (TRACE, "2026-12-23T07:14:23.295Z", "2026-12-23T07:15:37.5645657Z",
           json.dumps([ROOT]), 1, f"{ENV}_{BOT}", "helpdesk",
           "Autonomous", "session-1")
    microsoft, _ = client(TOKEN, table(columns, row, ("bad-id",) + row[1:]))
    [trace] = microsoft.changed_traces(START)
    assert trace.span_ids == {ROOT} and trace.has_root
    assert (trace.environment_id, trace.bot_id) == (ENV, BOT)
    assert (trace.channel, trace.conversation_id) == ("Autonomous", "session-1")
    assert trace.started == START and trace.newest > START + timedelta(seconds=70)


def test_full_content_replaces_the_short_copy():
    span = ("2026-12-23T07:14:23.295Z", TRACE, ROOT, TRACE, "InvokeAgent", "False", 12.5,
            json.dumps({"gen_ai.input.messages": '[{"role": "us', "user.id": "u"}))
    content = (TRACE, ROOT, messages("user", "full question"), "", "", "")
    microsoft, _ = client(
        TOKEN,
        table(("timestamp", "operation_Id", "id", "operation_ParentId", "name",
               "success", "duration", "customDimensions"), span),
        table(("operation_Id", "id", "inputMessages", "outputMessages",
               "toolCallArguments", "toolCallResult"), content),
    )
    [found] = microsoft.fetch_spans([TRACE], START)[TRACE]
    assert found.is_root and not found.success
    assert "full question" in found.attributes["gen_ai.input.messages"]


def test_trace_ids_are_checked_before_they_enter_a_query():
    microsoft, session = client()
    with pytest.raises(ValueError):
        microsoft.fetch_spans(['") | take 1'], START)
    assert session.calls == []
