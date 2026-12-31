import pytest
from helpers import BOT, ENV, agent, make_config
from test_microsoft import Response, Session

from copilot_studio_agent.aw import AgentApi
from copilot_studio_agent.config import Target
from copilot_studio_agent.http import HttpError


def register(answer):
    session = Session(answer)
    api = AgentApi(make_config().insightfinder, ENV, session)
    return api.register(agent()), session.calls[0]


def test_request_and_ready():
    ready = {"status": "READY", "ifproject": "p-Workflow-Trace", "ifsystem": "p"}
    target, (method, url, kwargs) = register(Response(ready))
    assert target == Target("p-Workflow-Trace", "p")
    assert (method, url) == ("POST", "https://aw.example.com/if/external-agent")
    assert kwargs["headers"] == {"X-License-Key": "test-key", "X-User-Name": "demo"}
    assert kwargs["json"] == {
        "source": "copilot-studio",
        "environmentId": ENV,
        "agentId": BOT,
        "name": "helpdesk",
        "createdBy": "Example User",
        "createdTime": "2026-12-21T15:39:20Z",
        "lastPublishedTime": None,
    }


def test_pending():
    pending = {"status": "PENDING", "ifproject": None, "ifsystem": None}
    assert register(Response(pending))[0] is None


@pytest.mark.parametrize(
    "answer",
    [
        Response({"status": "READY", "ifproject": None, "ifsystem": None}),
        Response({"status": "FAILED"}),
        Response([]),
        Response({}, 401),
        Response({}, 302),
    ],
)
def test_other_answers_are_errors(answer):
    with pytest.raises(HttpError):
        register(answer)
