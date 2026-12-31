import json
from dataclasses import replace
from datetime import timedelta

from helpers import (
    BOT, CHILD, CHILD_BOT, ENV, NOW, ROOT, START,
    agent_span, make_config, multi_agent_trace,
)
from test_collector import Api, Microsoft
from test_microsoft import TOKEN, Response, client

from copilot_studio_agent.collector import Collector
from copilot_studio_agent.http import HttpError
from copilot_studio_agent.microsoft import TranscriptRow
from copilot_studio_agent.state import State
from copilot_studio_agent.tokens import count_tokens
from copilot_studio_agent.transcripts import missing_tool_calls, parse_transcript
from test_transform import attributes

SEARCH = {"query": "vpn"}
PAGES = {"pages": "a long search result " * 50}


def activity(offset, call=None, result=None, arguments=None):
    time = START + timedelta(seconds=offset)
    entry = {"timestamp": int(time.timestamp()), "timestampMs": int(time.timestamp() * 1000)}
    if call:
        entry["name"] = "ToolCallTrace:Completed"
        entry["value"] = {"toolCallId": call, "filledParameters": arguments, "result": result}
    return entry


def content(*activities):
    return json.dumps({"activities": activities})


def with_bot(span, bot_id=BOT):
    span.attributes["microsoft.a365.agent.platform.id"] = f"{ENV}_{bot_id}"
    return span


class WithTranscripts(Microsoft):
    def __init__(self, spans):
        super().__init__(spans)
        self.summary = {"newest": START + timedelta(minutes=1)}
        self.rows = {}
        self.reads = 0
        self.fail = False

    def changed_traces(self, cursor):
        return [replace(t, conversation_id="session-1") for t in super().changed_traces(cursor)]

    def list_transcripts(self, since):
        if self.fail:
            raise HttpError("Dataverse is down")
        return list(self.rows)

    def read_transcript(self, transcript_id):
        self.reads += 1
        return next(v for k, v in self.rows.items() if k.transcript_id == transcript_id)


class Exporter:
    def __init__(self):
        self.sent = []

    def export(self, request, target):
        self.sent.append(attributes(request))


class Rig:
    def __init__(self, tmp_path, spans, wait=3600):
        self.microsoft = WithTranscripts(spans)
        self.exporter = Exporter()
        self.now = NOW
        config = make_config(collector={"transcriptWaitSeconds": wait})
        self.collector = Collector(
            config, self.microsoft, Api(), self.exporter,
            State(str(tmp_path / "state.db")), lambda: self.now,
        )

    def add(self, transcript_id, bot_id, *activities, conversation="session-1"):
        row = TranscriptRow(transcript_id, f"{conversation}_x", bot_id)
        self.microsoft.rows[row] = content(*activities)

    def cycle(self, minutes=1):
        assert self.collector.run_once()
        self.now += timedelta(minutes=minutes)
        return self.exporter.sent


def test_trace_waits_for_the_transcript_and_counts_the_search(tmp_path):
    rig = Rig(tmp_path, [with_bot(agent_span())])
    rig.add("other", BOT, activity(5, "s0", PAGES, SEARCH), conversation="session-2")
    assert rig.cycle() == []
    rig.add("t1", BOT, activity(0), activity(5, "s1", PAGES, SEARCH), activity(39))
    (sent,) = rig.cycle()
    expected = count_tokens("My VPN drops") + count_tokens(json.dumps(PAGES))
    assert sent[ROOT]["chat.prompt_tokens"] == str(expected)
    output = count_tokens("Restart it") + count_tokens(json.dumps(SEARCH))
    assert sent[ROOT]["chat.completion_tokens"] == str(output)
    assert "long search result" not in str(sent)
    assert len(rig.cycle()) == 1 and rig.microsoft.reads == 1


def test_trace_is_sent_without_a_transcript_after_the_wait(tmp_path):
    rig = Rig(tmp_path, [with_bot(agent_span())])
    rig.microsoft.fail = True
    assert rig.cycle(minutes=50) == []
    rig.now += timedelta(minutes=2)
    (sent,) = rig.cycle()
    assert sent[ROOT]["chat.prompt_tokens"] == str(count_tokens("My VPN drops"))


def test_no_wait_when_off(tmp_path):
    assert len(Rig(tmp_path, [with_bot(agent_span())], wait=0).cycle()) == 1


def test_trace_waits_for_the_transcripts_of_all_agents(tmp_path):
    root, tool, child = multi_agent_trace()
    with_bot(root), with_bot(child, CHILD_BOT)
    tool.attributes["gen_ai.tool.call.id"] = "delegate"
    rig = Rig(tmp_path, [root, tool, child])
    rig.add("t1", BOT, activity(1), activity(30, "delegate", PAGES, SEARCH))
    assert rig.cycle() == []
    rig.add("t2", CHILD_BOT, activity(9), activity(15, "s1", PAGES, SEARCH))
    (sent,) = rig.cycle()
    search = count_tokens(json.dumps(PAGES))
    own = count_tokens("check VPN") + search
    assert sent[CHILD]["prompt_tokens"] == str(own)
    total = own + count_tokens("My VPN drops") + count_tokens('{"is_error": false}')
    assert sent[ROOT]["chat.prompt_tokens"] == str(total)


def test_a_call_belongs_to_the_question_that_was_running():
    first = with_bot(agent_span(offset=0))
    second = with_bot(agent_span(CHILD, offset=100))
    row = TranscriptRow("t", "session-1_x", BOT)
    found = parse_transcript(row, content(activity(5, "a"), activity(110, "b")))
    assert [c.call_id for c in missing_tool_calls([first], [found])[ROOT]] == ["a"]
    assert [c.call_id for c in missing_tool_calls([second], [found])[CHILD]] == ["b"]
    assert parse_transcript(row, "") is None


def test_read_transcripts():
    row = {
        "conversationtranscriptid": "t1", "name": "c_b",
        "_bot_conversationtranscriptid_value": BOT.upper(),
    }
    microsoft, session = client(
        TOKEN, Response({"value": [row]}), Response({"content": "{}"})
    )
    assert microsoft.list_transcripts(START) == [TranscriptRow("t1", "c_b", BOT)]
    assert "createdon%20ge%202026-12-23T07" in session.calls[1][1]
    assert microsoft.read_transcript("t1") == "{}"
    assert "conversationtranscripts(t1)?$select=content" in session.calls[2][1]
