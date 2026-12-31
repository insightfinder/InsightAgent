from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .microsoft import Span, TranscriptRow, split_platform_id

TOOL_COMPLETED = "ToolCallTrace:Completed"
CLOCK_MARGIN = timedelta(seconds=2)


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    time: datetime
    arguments: str
    result: str


@dataclass(frozen=True)
class Transcript:
    name: str
    bot_id: str
    started: datetime
    ended: datetime
    tool_calls: tuple[ToolCall, ...]

    def covers(self, span: Span) -> bool:
        return (
            self.bot_id == _bot_id(span)
            and self.started - CLOCK_MARGIN <= _end(span)
            and span.start <= self.ended + CLOCK_MARGIN
        )


def _bot_id(span: Span) -> str:
    platform_id = span.attributes.get("microsoft.a365.agent.platform.id")
    return split_platform_id(platform_id or "")[1]


def _end(span: Span) -> datetime:
    return span.start + timedelta(milliseconds=span.duration_ms)


def _time(activity: dict[str, Any]) -> datetime | None:
    milliseconds = activity.get("timestampMs")
    seconds = activity.get("timestamp")
    if milliseconds:
        return datetime.fromtimestamp(float(milliseconds) / 1000, timezone.utc)
    return datetime.fromtimestamp(float(seconds), timezone.utc) if seconds else None


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def parse_transcript(row: TranscriptRow, content: str) -> Transcript | None:
    """Return None when the transcript has no activity with a time."""
    times = []
    calls = []
    for activity in json.loads(content or "{}").get("activities") or []:
        time = _time(activity)
        if time is None:
            continue
        times.append(time)
        value = activity.get("value")
        if activity.get("name") == TOOL_COMPLETED and isinstance(value, dict):
            calls.append(
                ToolCall(
                    call_id=str(value.get("toolCallId") or ""),
                    time=time,
                    arguments=_text(value.get("filledParameters")),
                    result=_text(value.get("result")),
                )
            )
    if not times:
        return None
    return Transcript(row.name, row.bot_id, min(times), max(times), tuple(calls))


def _named_agent_spans(spans: Iterable[Span]) -> list[Span]:
    return [
        span
        for span in spans
        if span.attributes.get("gen_ai.operation.name") == "invoke_agent"
        and span.attributes.get("gen_ai.agent.name")
    ]


def all_covered(spans: list[Span], transcripts: list[Transcript]) -> bool:
    return all(
        any(transcript.covers(span) for transcript in transcripts)
        for span in _named_agent_spans(spans)
    )


def missing_tool_calls(
    spans: list[Span], transcripts: list[Transcript]
) -> dict[str, list[ToolCall]]:
    """Tool calls that have no span in the trace, by the ID of their agent span."""
    known = {span.attributes.get("gen_ai.tool.call.id") for span in spans}
    result: dict[str, list[ToolCall]] = {}
    for transcript in transcripts:
        for call in transcript.tool_calls:
            if call.call_id in known:
                continue
            for span in _named_agent_spans(spans):
                if (
                    transcript.bot_id == _bot_id(span)
                    and span.start - CLOCK_MARGIN <= call.time <= _end(span) + CLOCK_MARGIN
                ):
                    result.setdefault(span.span_id, []).append(call)
                    break
    return result
