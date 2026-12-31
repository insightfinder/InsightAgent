import json
import sqlite3
from dataclasses import replace
from datetime import timedelta

import pytest
from helpers import (
    BOT, ENV, NOW, START, agent, agent_span, make_config, summary,
)
from test_microsoft import TOKEN, Response, client

from copilot_studio_agent.collector import Collector
from copilot_studio_agent.config import Target
from copilot_studio_agent.exporter import ExportError
from copilot_studio_agent.http import HttpError
from copilot_studio_agent.microsoft import (
    TranscriptRow, Workflow, WorkflowNode, WorkflowRun,
)
from copilot_studio_agent.state import State
from copilot_studio_agent.tokens import count_tokens
from copilot_studio_agent.transform import run_ids

FLOW = "44444444-4444-4444-4444-444444444444"
INLINE = "55555555-5555-5555-5555-555555555555"
AGENT_TARGET = Target("agent-project", "agent")
FLOW_TARGET = Target("flow-project", "flow")
NODES = {"Agent": "Agent", "Agent_2": "Agent 2", "Agent_3": "Agent 3"}
FLOW_AGENT = agent(FLOW, "my-workflow")


def run(run_id="run-1", conversations=("c1", "c2", "c3"), ended=START + timedelta(seconds=46),
        status="Succeeded", started=START - timedelta(seconds=3)):
    nodes = tuple(
        WorkflowNode(name, frozenset({value}))
        for name, value in zip(NODES.values(), conversations)
    )
    return WorkflowRun(FLOW, run_id, status, started, ended, nodes)


def node_trace(number, conversation=None):
    """Node 1 calls an existing agent, the others are agents made in the workflow."""
    span = agent_span(
        str(number) * 16, question=f"q{number}", answer=f"a{number}",
        name="vpn-agent" if number == 1 else "", conversation=conversation or f"c{number}",
        offset=number * 10, trace=str(number) * 32,
    )
    found = replace(
        summary([span], bot_id=BOT if number == 1 else INLINE, name="vpn-agent" if number == 1 else ""),
        channel="Autonomous" if number == 1 else "Workflow Agents",
        conversation_id=conversation or f"c{number}",
    )
    return found, [span]


class Microsoft:
    def __init__(self, traces, runs):
        self.traces, self.runs = list(traces), list(runs)
        self.runs_error = None
        self.reads = 0

    def list_agents(self):
        return [agent(name="vpn-agent")]

    def list_workflows(self):
        return [Workflow(FLOW_AGENT, NODES)]

    def list_runs(self, workflow_id, since):
        if self.runs_error:
            raise self.runs_error
        return [replace(r, nodes=()) for r in self.runs if r.started >= since]

    def read_run(self, workflow, run_id):
        self.reads += 1
        return next(r for r in self.runs if r.run_id == run_id)

    def changed_traces(self, cursor):
        return [found for found, _ in self.traces]

    def fetch_spans(self, trace_ids, started):
        return {found.trace_id: spans for found, spans in self.traces if found.trace_id in trace_ids}


class Api:
    def body(self, found):
        return {"agentId": found.bot_id}

    def register(self, found):
        return FLOW_TARGET if found.bot_id == FLOW else AGENT_TARGET


class Exporter:
    def __init__(self):
        self.sent = []
        self.fail = False

    def export(self, request, target):
        if self.fail:
            raise ExportError("UNAVAILABLE")
        self.sent.append((list(request.resource_spans[0].scope_spans[0].spans), target))


class Rig:
    def __init__(self, tmp_path, traces, runs, workflows=True):
        self.microsoft = Microsoft(traces, runs)
        self.exporter = Exporter()
        self.now = NOW
        self.path = str(tmp_path / "state.db")
        self.config = make_config(collector={"workflows": workflows})
        self.restart()

    def restart(self):
        self.state = State(self.path)
        self.collector = Collector(
            self.config, self.microsoft, Api(), self.exporter, self.state, lambda: self.now
        )

    def cycle(self, minutes=1):
        healthy = self.collector.run_once()
        self.now += timedelta(minutes=minutes)
        return healthy


def values(span):
    return {a.key: a.value.string_value for a in span.attributes}


ALL = [node_trace(n) for n in (3, 1, 2)]


def test_one_run_becomes_one_trace(tmp_path):
    rig = Rig(tmp_path, ALL, [run()])
    assert rig.cycle()
    rig.cycle()
    rig.restart()
    rig.cycle()
    [(spans, target)] = rig.exporter.sent
    trace_id, first_id = run_ids(run())
    assert target == FLOW_TARGET
    assert {s.trace_id.hex() for s in spans} == {trace_id}
    assert [s.name for s in spans] == ["my-workflow", "vpn-agent", "Agent 2", "Agent 3"]
    first, *nodes = spans
    assert first.span_id.hex() == first_id and first.parent_span_id == b""
    assert {s.parent_span_id.hex() for s in nodes} == {first_id}
    assert first.start_time_unix_nano < nodes[0].start_time_unix_nano
    assert first.end_time_unix_nano - first.start_time_unix_nano == 49 * 10**9
    assert values(first)["iftracer.span.kind"] == "workflow"
    assert "chat.prompt" not in values(first)
    assert [values(s)["chat.prompt"] for s in nodes] == ["q1", "q2", "q3"]
    assert [values(s)["microsoft.trace_id"] for s in nodes] == [str(n) * 32 for n in (1, 2, 3)]
    assert {values(s)["x-session-id"] for s in spans} == {"run-1"}


def test_two_runs_at_the_same_time_are_not_mixed(tmp_path):
    other = ("d1", "d2", "d3")
    second = []
    for number, conversation in enumerate(other, 1):
        found, [span] = node_trace(number, conversation)
        trace_id = "def"[number - 1] * 32
        second.append((replace(found, trace_id=trace_id), [replace(span, trace_id=trace_id)]))
    rig = Rig(tmp_path, ALL + second, [run(), run("run-2", other)])
    rig.cycle()
    assert len(rig.exporter.sent) == 2
    for spans, _ in rig.exporter.sent:
        first, *nodes = spans
        originals = {values(s)["microsoft.trace_id"][0] for s in nodes}
        assert originals == ({"1", "2", "3"} if values(first)["x-session-id"] == "run-1"
                             else {"d", "e", "f"})


def test_waits_for_the_end_of_the_run(tmp_path):
    rig = Rig(tmp_path, ALL[1:], [run(ended=None, conversations=("c1",))])
    rig.cycle()
    assert rig.exporter.sent == [] and len(rig.state.pending()) == 2
    rig.microsoft.traces, rig.microsoft.runs = ALL, [run()]
    rig.cycle()
    assert [len(spans) for spans, _ in rig.exporter.sent] == [4]


def test_waits_for_missing_traces_then_adds_a_late_one(tmp_path):
    rig = Rig(tmp_path, ALL[1:], [run()])
    rig.cycle()
    assert rig.exporter.sent == []
    rig.cycle(minutes=10)
    rig.cycle()
    assert [len(spans) for spans, _ in rig.exporter.sent] == [3]
    rig.microsoft.traces = ALL
    rig.cycle()
    [_, (late, _)] = rig.exporter.sent
    assert [s.name for s in late] == ["Agent 3"]
    assert (late[0].trace_id.hex(), late[0].parent_span_id.hex()) == run_ids(run())


def test_failed_send_is_tried_again_in_full(tmp_path):
    rig = Rig(tmp_path, ALL, [run()])
    rig.exporter.fail = True
    rig.cycle()
    rig.exporter.fail = False
    rig.cycle()
    assert [len(spans) for spans, _ in rig.exporter.sent] == [4]
    assert rig.microsoft.reads == 1


def test_failed_run_is_marked(tmp_path):
    rig = Rig(tmp_path, ALL[1:], [run(conversations=("c1", "c2"), status="Failed")])
    rig.cycle()
    [([first, *_], _)] = rig.exporter.sent
    assert first.status.code == 2 and values(first)["error"] == "true"


def test_agent_started_on_its_own_goes_to_the_agent(tmp_path):
    rig = Rig(tmp_path, [node_trace(1, "other")], [run()])
    rig.cycle()
    [(spans, target)] = rig.exporter.sent
    assert target == AGENT_TARGET and spans[0].trace_id.hex() == "1" * 32


def test_run_read_error_holds_the_traces(tmp_path):
    rig = Rig(tmp_path, ALL, [run()])
    rig.microsoft.runs_error = HttpError("down", 503)
    for _ in range(20):
        rig.cycle()
    assert rig.exporter.sent == [] and len(rig.state.pending()) == 3
    rig.microsoft.runs_error = None
    rig.cycle()
    assert [len(spans) for spans, _ in rig.exporter.sent] == [4]


def test_no_access_keeps_inline_traces_and_sends_the_agent(tmp_path):
    rig = Rig(tmp_path, ALL, [run()])
    rig.microsoft.runs_error = HttpError("not an owner", 403)
    for _ in range(20):
        rig.cycle()
    assert [target for _, target in rig.exporter.sent] == [AGENT_TARGET]
    assert len(rig.state.pending()) == 2


def test_inline_trace_without_a_run_is_skipped_after_a_while(tmp_path):
    rig = Rig(tmp_path, [node_trace(2, "other")], [])
    rig.cycle(minutes=16)
    assert len(rig.state.pending()) == 1
    rig.cycle()
    assert rig.state.pending() == [] and rig.exporter.sent == []


def test_off_by_default(tmp_path):
    assert make_config().collector.workflows is False
    rig = Rig(tmp_path, ALL, [run()], workflows=False)
    rig.cycle()
    assert [target for _, target in rig.exporter.sent] == [AGENT_TARGET]
    assert rig.state.pending() == []


def test_old_state_file_is_upgraded(tmp_path):
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE pending (trace_id TEXT PRIMARY KEY, first_seen TEXT NOT NULL,"
        " started TEXT NOT NULL, newest TEXT NOT NULL, span_ids TEXT NOT NULL,"
        " has_root INTEGER NOT NULL, environment_id TEXT NOT NULL, bot_id TEXT NOT NULL,"
        " agent_name TEXT NOT NULL)"
    )
    time = START.isoformat()
    db.execute(
        "INSERT INTO pending VALUES ('t', ?, ?, ?, '[]', 1, 'e', 'b', 'n')", (time,) * 3
    )
    db.commit()
    db.close()
    for _ in range(2):
        state = State(path)
        [old] = state.pending()
        assert (old.summary.agent_name, old.summary.channel) == ("n", "")
        state.record_changes([node_trace(2)[0]], NOW, NOW)
        assert state.pending()[-1].summary.conversation_id == "c2"
        state.finish("2" * 32, [], NOW)
        state.close()


def node(description, **extra):
    host = {"apiId": "/providers/Microsoft.PowerApps/apis/shared_agentnode"}
    return {"type": "OpenApiConnection", "inputs": {"host": host},
            "metadata": {"description": description}, **extra}


def test_workflow_definition():
    import json
    actions = {
        "Agent": node("Agent"),
        "Text": {"type": "Compose", "inputs": "plain text"},
        "If": {"type": "If", "actions": {"Agent_2": node("Agent 2")},
               "else": {"actions": {"Agent_3": node("Agent 3")}}},
        "Switch": {"type": "Switch", "cases": {"a": {"actions": {"Agent_4": node("Agent 4")}}},
                   "default": {"actions": {"Agent_5": node("")}}},
    }
    definition = {"properties": {"definition": {"actions": actions}}}
    rows = {"value": [
        {"workflowid": FLOW.upper(), "name": "my-workflow", "createdon": "2026-12-23T08:05:38Z",
         "clientdata": json.dumps(definition)},
        {"workflowid": "x", "name": "no agents", "clientdata": None},
    ]}
    microsoft, _ = client(TOKEN, Response(rows))
    [found] = microsoft.list_workflows()
    assert (found.agent.bot_id, found.agent.name) == (FLOW, "my-workflow")
    assert found.nodes == {"Agent": "Agent", "Agent_2": "Agent 2", "Agent_3": "Agent 3",
                           "Agent_4": "Agent 4", "Agent_5": "Agent_5"}


def test_run_history():
    base = {"startTime": "2026-12-28T08:38:01.5488703Z", "status": "Succeeded"}
    link = "https://content.example.com/x?sig=secret"
    row = {"name": "run-1", "properties": {
        **base, "endTime": "2026-12-28T08:38:47.378548Z",
        "actions": {
            "Agent": {"outputsLink": {"uri": link}}, "Agent_2": {"outputsLink": {"uri": link}},
            "Agent_3": {"status": "Skipped"}, "Mail": {"outputsLink": {"uri": link}},
        }}}
    microsoft, session = client(
        TOKEN, Response({"value": [{"name": "run-1", "properties": base}]}), Response(row),
        Response({"body": {"conversationId": "c1"}}),
        Response({"body": {"activities": [{"type": "typing"}, {"conversation": {"id": "c2"}}]}}),
    )
    [listed] = microsoft.list_runs(FLOW, START)
    assert listed.ended is None and listed.nodes == ()
    found = microsoft.read_run(Workflow(FLOW_AGENT, NODES), "run-1")
    assert found.nodes == (WorkflowNode("Agent", frozenset({"c1"})),
                           WorkflowNode("Agent 2", frozenset({"c2"})))
    assert ENV in session.calls[1][1] and "startTime+ge+" in session.calls[1][1]
    links = [call for call in session.calls if call[1] == link]
    assert len(links) == 2 and all("headers" not in call[2] for call in links)


def test_run_token_is_not_sent_to_another_host():
    page = {"value": [], "nextLink": "https://api.flow.microsoft.com.evil.test/x"}
    microsoft, session = client(TOKEN, Response(page))
    with pytest.raises(HttpError, match="another host"):
        microsoft.list_runs(FLOW, START)
    assert len(session.calls) == 2


def test_run_waits_only_for_the_transcript_of_the_existing_agent(tmp_path):
    rig = Rig(tmp_path, ALL, [run()])
    rig.config = make_config(collector={"workflows": True, "transcriptWaitSeconds": 3600})
    rig.restart()
    rows = []
    rig.microsoft.list_transcripts = lambda since: rows
    call = {"toolCallId": "s1", "filledParameters": None, "result": "found it"}
    time = int((START + timedelta(seconds=12)).timestamp())
    activity = {"timestamp": time, "name": "ToolCallTrace:Completed", "value": call}
    rig.microsoft.read_transcript = lambda _: json.dumps({"activities": [activity]})
    existing = next(spans[0] for found, spans in ALL if found.agent_name)
    existing.attributes["microsoft.a365.agent.platform.id"] = f"{ENV}_{BOT}"
    assert rig.cycle() and rig.exporter.sent == []
    rows.append(TranscriptRow("t1", "c1_x", BOT))
    rig.cycle()
    ((spans, target),) = rig.exporter.sent
    assert target == FLOW_TARGET and len(spans) == 4
    tokens = {s.span_id.hex(): values(s).get("chat.prompt_tokens") for s in spans}
    assert tokens["1" * 16] == str(count_tokens("q1") + count_tokens("found it"))
    assert tokens["2" * 16] == str(count_tokens("q2"))
