from dataclasses import replace
from datetime import timedelta

import pytest
from helpers import (
    BOT, CHILD, CHILD_BOT, NOW, ROOT, START, TOOL, TRACE,
    agent, agent_span, make_config, multi_agent_trace, summary,
)

from copilot_studio_agent.collector import Collector
from copilot_studio_agent.config import Target
from copilot_studio_agent.exporter import ExportError
from copilot_studio_agent.http import HttpError
from copilot_studio_agent.state import State

READY = Target("helpdesk-Workflow-Trace", "helpdesk")


class Microsoft:
    def __init__(self, spans=(), agents=(agent(),)):
        self.agents = list(agents)
        self.spans = list(spans)
        self.summary = {}
        self.cursors = []
        self.fetches = 0
        self.fail_agents = False

    def list_agents(self):
        if self.fail_agents:
            raise HttpError("Dataverse is down")
        return self.agents

    def changed_traces(self, cursor):
        self.cursors.append(cursor)
        return [summary(self.spans, **self.summary)] if self.spans else []

    def fetch_spans(self, trace_ids, started):
        self.fetches += 1
        return {TRACE: self.spans}


class Api:
    def __init__(self, *answers):
        self.answers = list(answers) or [READY]
        self.calls = 0

    def body(self, found):
        return {"agentId": found.bot_id}

    def register(self, found):
        self.calls += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class Exporter:
    def __init__(self):
        self.sent = []
        self.fail = False

    def export(self, request, target):
        if self.fail:
            raise ExportError("UNAVAILABLE")
        spans = request.resource_spans[0].scope_spans[0].spans
        self.sent.append(([s.span_id.hex() for s in spans], target))


class Rig:
    def __init__(self, tmp_path, spans=(), api=None, now=NOW, agents=(agent(),), **config):
        self.config = make_config(**config)
        self.path = str(tmp_path / "state.db")
        self.microsoft = Microsoft(spans, agents)
        self.api = api or Api()
        self.exporter = Exporter()
        self.now = now
        self.restart()

    def restart(self):
        self.state = State(self.path)
        exporter = None if self.config.dry_run else self.exporter
        self.collector = Collector(
            self.config, self.microsoft, self.api, exporter, self.state, lambda: self.now
        )

    def cycle(self, minutes=1):
        healthy = self.collector.run_once()
        self.now += timedelta(minutes=minutes)
        return healthy


def test_complete_trace_goes_to_the_main_agent_once(tmp_path):
    rig = Rig(tmp_path, multi_agent_trace())
    assert rig.cycle()
    rig.cycle()
    rig.restart()
    rig.cycle()
    assert rig.exporter.sent == [([ROOT, TOOL, CHILD], READY)]
    assert rig.api.calls == 1


def test_cursor_moves_with_overlap_and_survives_a_restart(tmp_path):
    rig = Rig(tmp_path)
    rig.cycle()
    rig.restart()
    rig.now += timedelta(days=3)
    rig.cycle()
    assert rig.microsoft.cursors == [NOW - timedelta(minutes=2)] * 2


def test_failed_read_does_not_move_the_cursor(tmp_path):
    rig = Rig(tmp_path)
    rig.microsoft.changed_traces = lambda cursor: (_ for _ in ()).throw(HttpError("x"))
    assert not rig.cycle()
    assert rig.state.cursor() == NOW


def test_waits_until_the_trace_is_quiet(tmp_path):
    rig = Rig(tmp_path, [agent_span()], now=START + timedelta(seconds=90))
    rig.cycle(minutes=0.6)
    assert rig.exporter.sent == []
    rig.cycle()
    assert len(rig.exporter.sent) == 1


def test_waits_for_the_first_span_when_an_agent_runs_long(tmp_path):
    rig = Rig(tmp_path, multi_agent_trace()[1:])
    rig.cycle()
    assert rig.exporter.sent == []
    rig.microsoft.spans = multi_agent_trace()
    rig.microsoft.summary = {"newest": rig.now - timedelta(minutes=2)}
    rig.cycle()
    assert rig.exporter.sent == [([ROOT, TOOL, CHILD], READY)]


def test_sends_without_the_first_span_after_the_limit(tmp_path):
    rig = Rig(tmp_path, multi_agent_trace()[1:])
    for _ in range(8):
        rig.cycle()
    assert rig.exporter.sent == [([TOOL, CHILD], READY)]


def test_late_span_is_sent_alone(tmp_path):
    rig = Rig(tmp_path, multi_agent_trace()[:2])
    rig.cycle()
    rig.microsoft.spans = multi_agent_trace()
    rig.cycle()
    assert [spans for spans, _ in rig.exporter.sent] == [[ROOT, TOOL], [CHILD]]


def test_trace_is_held_until_the_agent_is_ready(tmp_path):
    rig = Rig(tmp_path, [agent_span()], api=Api(None, None, READY))
    rig.cycle(minutes=30)
    rig.microsoft.spans, held = [], rig.microsoft.spans
    rig.cycle(minutes=30)
    assert rig.exporter.sent == [] and rig.microsoft.fetches == 0
    rig.restart()
    rig.microsoft.fetch_spans = lambda ids, started: {TRACE: held}
    rig.cycle()
    assert rig.exporter.sent == [([ROOT], READY)]


def test_failed_send_is_tried_again(tmp_path):
    rig = Rig(tmp_path, [agent_span()])
    rig.exporter.fail = True
    rig.cycle()
    rig.exporter.fail = False
    rig.cycle()
    assert len(rig.exporter.sent) == 1


def test_trace_that_never_becomes_ready_is_dropped(tmp_path):
    rig = Rig(tmp_path, [agent_span()], api=Api(None))
    rig.cycle()
    rig.microsoft.spans = []
    rig.now += timedelta(days=8)
    rig.cycle()
    assert rig.state.pending() == [] and rig.exporter.sent == []


@pytest.mark.parametrize(
    "changes", [{"name": ""}, {"environment": "other"}, {"bot_id": ""}]
)
def test_traces_that_have_no_agent_in_aw_are_skipped(tmp_path, changes):
    rig = Rig(tmp_path, [agent_span()])
    rig.microsoft.summary = changes
    rig.cycle()
    assert rig.exporter.sent == [] and rig.state.pending() == []


def test_changed_agent_is_sent_again(tmp_path):
    rig = Rig(tmp_path)
    rig.cycle()
    rig.microsoft.agents = [replace(agent(), name="new name")]
    rig.cycle()
    rig.cycle()
    assert rig.api.calls == 2


def test_known_agent_still_gets_traces_when_other_steps_fail(tmp_path):
    rig = Rig(tmp_path)
    rig.cycle()
    rig.microsoft.fail_agents = True
    rig.microsoft.spans = [agent_span()]
    assert not rig.cycle()
    assert len(rig.exporter.sent) == 1


def test_api_outage_stops_after_one_agent_but_a_bad_agent_does_not(tmp_path):
    agents = (agent(), agent(CHILD_BOT, "vpn"))
    down = Rig(tmp_path, api=Api(HttpError("down", 503)), agents=agents)
    down.cycle()
    assert down.api.calls == 1
    (tmp_path / "b").mkdir()
    bad = Rig(tmp_path / "b", api=Api(HttpError("bad", 400), READY), agents=agents)
    bad.cycle()
    assert bad.api.calls == 2


def test_static_target_needs_no_api(tmp_path):
    fixed = {"staticTargets": {BOT: {"project": "p", "system": "s"}}}
    rig = Rig(tmp_path, [agent_span()], insightfinder=fixed)
    rig.cycle()
    assert rig.exporter.sent == [([ROOT], Target("p", "s"))] and rig.api.calls == 0


def test_one_bad_trace_does_not_stop_the_cycle(tmp_path):
    rig = Rig(tmp_path, [replace(agent_span(), span_id="not hex")])
    rig.cycle()
    assert rig.exporter.sent == [] and len(rig.state.pending()) == 1


def test_dry_run_prints_and_sends_nothing(tmp_path, capsys):
    rig = Rig(tmp_path, [agent_span()], dryRun=True)
    rig.cycle()
    output = capsys.readouterr().out
    assert '"chat.prompt": "My VPN drops"' in output and BOT in output
    assert rig.api.calls == 0 and rig.exporter.sent == []
