import json
from datetime import datetime, timedelta, timezone

from copilot_studio_agent.config import parse_config
from copilot_studio_agent.microsoft import Agent, Span, TraceSummary

ENV = "11111111-1111-1111-1111-111111111111"
BOT = "22222222-2222-2222-2222-222222222222"
CHILD_BOT = "33333333-3333-3333-3333-333333333333"
TRACE = "a" * 32
ROOT, TOOL, CHILD = "1" * 16, "2" * 16, "3" * 16
START = datetime(2026, 12, 23, 7, 14, 23, 295000, tzinfo=timezone.utc)
NOW = START + timedelta(minutes=10)


def raw_config(**changes):
    raw = {
        "dryRun": False,
        "microsoft": {
            "tenantId": "tenant",
            "clientId": "client",
            "environmentId": ENV,
            "dataverseUrl": "https://org.example.com/",
            "appInsightsAppId": "app",
        },
        "insightfinder": {"url": "https://aw.example.com", "username": "demo"},
        "traceServer": {"endpoint": "localhost:1"},
    }
    for key, value in changes.items():
        if isinstance(value, dict):
            raw.setdefault(key, {}).update(value)
        else:
            raw[key] = value
    return raw


def make_config(**changes):
    env = {"COPILOT_CLIENT_SECRET": "test-secret", "IF_LICENSE_KEY": "test-key"}
    return parse_config(raw_config(**changes), env)


def agent(bot_id=BOT, name="helpdesk"):
    return Agent(bot_id, name, "Example User", "2026-12-21T15:39:20Z", None)


def messages(role, text):
    return json.dumps([{"role": role, "parts": [{"content": text, "type": "text"}]}])


def agent_span(span_id=ROOT, parent="", question="My VPN drops", answer="Restart it",
               name="helpdesk", conversation="session-1", offset=0.0, trace=TRACE):
    return Span(
        trace_id=trace, span_id=span_id, parent_id=parent, name="InvokeAgent",
        start=START + timedelta(seconds=offset), duration_ms=39257.1661, success=True,
        attributes={
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": name,
            "gen_ai.request.model": "model-x",
            "gen_ai.conversation.id": conversation,
            "gen_ai.input.messages": messages("user", question),
            "gen_ai.output.messages": messages("assistant", answer),
            "user.id": "user-guid",
            "user.email": "user@example.com",
            "user.name": "Example User",
            "client.address": "203.0.113.10",
        },
    )


def tool_span(result=None, success=True):
    return Span(
        trace_id=TRACE, span_id=TOOL, parent_id=ROOT, name="ExecuteTool",
        start=START + timedelta(seconds=7), duration_ms=23195, success=success,
        attributes={
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "vpn-agent",
            "gen_ai.tool.call.arguments": '{"task": "check VPN"}',
            "gen_ai.tool.call.result": result or '{"is_error": false}',
            "gen_ai.conversation.id": "session-1",
        },
    )


def multi_agent_trace():
    return [
        agent_span(),
        tool_span(),
        agent_span(CHILD, TOOL, "check VPN", "Done", "vpn-agent", "session-2", 8),
    ]


def summary(spans, newest=START + timedelta(minutes=1), bot_id=BOT, environment=ENV,
            name="helpdesk"):
    return TraceSummary(
        trace_id=spans[0].trace_id, started=min(s.start for s in spans), newest=newest,
        span_ids=frozenset(s.span_id for s in spans),
        has_root=any(s.is_root for s in spans),
        environment_id=environment, bot_id=bot_id, agent_name=name,
    )
