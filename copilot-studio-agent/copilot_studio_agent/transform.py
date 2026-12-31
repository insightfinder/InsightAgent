from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.proto.trace.v1 import trace_pb2

from .microsoft import Span, WorkflowRun
from .tokens import count_tokens
from .transcripts import ToolCall

log = logging.getLogger(__name__)

SCOPE_NAME = "copilot-studio-agent"
INVOKE_AGENT = "invoke_agent"
EXECUTE_TOOL = "execute_tool"
OUTPUT_MESSAGES = "OutputMessages"
RUN_SUCCEEDED = "Succeeded"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _nanoseconds(value: datetime) -> int:
    delta = value - EPOCH
    seconds = delta.days * 86400 + delta.seconds
    return seconds * 1_000_000_000 + delta.microseconds * 1000


def message_text(messages: Any, role: str) -> str:
    """Join the text parts of the messages with this role."""
    if isinstance(messages, str):
        try:
            messages = json.loads(messages)
        except ValueError:
            log.warning("message content is not valid JSON, sending it as plain text")
            return messages
    if not isinstance(messages, list):
        return ""
    return "\n".join(
        str(part["content"])
        for message in messages
        if isinstance(message, dict) and message.get("role", role) == role
        for part in message.get("parts") or []
        if isinstance(part, dict) and part.get("type") == "text" and part.get("content")
    )


def _plain(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _tool_failed(span: Span) -> bool:
    if not span.success:
        return True
    result = span.attributes.get("gen_ai.tool.call.result")
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return False
    return isinstance(result, dict) and result.get("is_error") is True


def _is_agent(span: Span) -> bool:
    return span.attributes.get("gen_ai.operation.name") == INVOKE_AGENT


def main_span(spans: list[Span]) -> Span:
    """The first span of the trace, or the earliest agent span if it is missing."""
    for matches in (lambda s: s.is_root, _is_agent, lambda s: True):
        for span in spans:
            if matches(span):
                return span
    raise ValueError("empty trace")


def _span_tokens(span: Span) -> tuple[int, int]:
    """Input and output tokens of the text in this span, as the agent's model sees it."""
    source = span.attributes
    if _is_agent(span):
        return (
            count_tokens(message_text(source.get("gen_ai.input.messages"), "user")),
            count_tokens(message_text(source.get("gen_ai.output.messages"), "assistant")),
        )
    if source.get("gen_ai.operation.name") == EXECUTE_TOOL:
        return (
            count_tokens(_plain(source.get("gen_ai.tool.call.result"))),
            count_tokens(_plain(source.get("gen_ai.tool.call.arguments"))),
        )
    return 0, 0


def estimate_tokens(
    spans: list[Span], main: Span, calls: Mapping[str, list[ToolCall]]
) -> dict[str, tuple[int, int]]:
    """Estimated input and output tokens by span ID.

    Calls are the tool calls without a span, by the ID of their agent span.

    The main span gets the tokens of the whole trace. Every other agent span gets
    its own tokens and those of the tools it called.
    """
    by_id = {span.span_id: span for span in spans}
    totals: dict[str, tuple[int, int]] = {}

    def add(span_id: str, tokens: tuple[int, int]) -> None:
        known = totals.get(span_id, (0, 0))
        totals[span_id] = (known[0] + tokens[0], known[1] + tokens[1])

    for span in spans:
        if span.name == OUTPUT_MESSAGES:
            continue
        tokens = _span_tokens(span)
        for call in calls.get(span.span_id, ()):
            tokens = (
                tokens[0] + count_tokens(call.result),
                tokens[1] + count_tokens(call.arguments),
            )
        add(main.span_id, tokens)
        owner: Span | None = span
        seen: set[str] = set()
        while owner and not _is_agent(owner) and owner.span_id not in seen:
            seen.add(owner.span_id)
            owner = by_id.get(owner.parent_id)
        if owner and _is_agent(owner) and owner is not main:
            add(owner.span_id, tokens)
    return totals


def _token_attributes(
    span: Span, main: Span, tokens: dict[str, tuple[int, int]]
) -> dict[str, str]:
    """TraceServer adds up the chat.* counts of all spans, so only the main span has them."""
    if span.span_id not in tokens:
        return {}
    keys = (
        ("chat.prompt_tokens", "chat.completion_tokens")
        if span is main
        else ("prompt_tokens", "response_tokens")
    )
    result = {key: str(count) for key, count in zip(keys, tokens[span.span_id])}
    result["tokens.estimated"] = "true"
    return result


def _attributes(
    span: Span, main: Span, tokens: dict[str, tuple[int, int]]
) -> dict[str, str]:
    source = span.attributes
    result = {
        "x-session-id": _plain(main.attributes.get("gen_ai.conversation.id")),
        "chat.username": _plain(main.attributes.get("user.id")),
        "gen_ai.request.model": _plain(source.get("gen_ai.request.model")),
    }
    failed = not span.success
    if _is_agent(span):
        result["iftracer.span.kind"] = "agent"
        result["agent.display_name"] = _plain(source.get("gen_ai.agent.name"))
    elif source.get("gen_ai.operation.name") == EXECUTE_TOOL:
        failed = _tool_failed(span)
        result["iftracer.span.kind"] = "tool"
        result["tool.name"] = _plain(source.get("gen_ai.tool.name"))
        result["tool.args"] = _plain(source.get("gen_ai.tool.call.arguments"))
        result["tool.result"] = _plain(source.get("gen_ai.tool.call.result"))
        result["tool.is_error"] = "true" if failed else ""
    if span is main:
        result["chat.prompt"] = message_text(
            source.get("gen_ai.input.messages"), "user"
        )
        result["chat.response"] = message_text(
            source.get("gen_ai.output.messages"), "assistant"
        )
    result.update(_token_attributes(span, main, tokens))
    result["error"] = "true" if failed else ""
    return {key: value for key, value in result.items() if value}


def build_request(
    spans: list[Span],
    service_name: str,
    skip: Iterable[str] = (),
    calls: Mapping[str, list[ToolCall]] | None = None,
) -> ExportTraceServiceRequest:
    """Convert one complete trace. Spans in skip give context but are not sent."""
    skip = set(skip)
    main = main_span(spans)
    tokens = estimate_tokens(spans, main, calls or {})
    request, scope = _new_request(service_name)
    for span in spans:
        if span.span_id not in skip and span.name != OUTPUT_MESSAGES:
            _add_span(scope, span, _attributes(span, main, tokens))
    return request


def _new_request(
    service_name: str,
) -> tuple[ExportTraceServiceRequest, trace_pb2.ScopeSpans]:
    request = ExportTraceServiceRequest()
    resource = request.resource_spans.add()
    attribute = resource.resource.attributes.add()
    attribute.key = "service.name"
    attribute.value.string_value = service_name
    scope = resource.scope_spans.add()
    scope.scope.name = SCOPE_NAME
    return request, scope


def _add_span(
    scope: trace_pb2.ScopeSpans, span: Span, attributes: dict[str, str]
) -> None:
    start = _nanoseconds(span.start)
    target = scope.spans.add(
        trace_id=bytes.fromhex(span.trace_id),
        span_id=bytes.fromhex(span.span_id),
        parent_span_id=bytes.fromhex(span.parent_id),
        name=span.name,
        kind=trace_pb2.Span.SPAN_KIND_INTERNAL,
        start_time_unix_nano=start,
        end_time_unix_nano=start + round(span.duration_ms * 1_000_000),
    )
    target.status.code = (
        trace_pb2.Status.STATUS_CODE_ERROR
        if "error" in attributes
        else trace_pb2.Status.STATUS_CODE_OK
    )
    for key, value in attributes.items():
        entry = target.attributes.add()
        entry.key = key
        entry.value.string_value = value


def run_ids(run: WorkflowRun) -> tuple[str, str]:
    """The trace ID and first span ID of a run. The same run always gets the same IDs."""
    digest = hashlib.sha256(f"{run.workflow_id}/{run.run_id}".encode()).hexdigest()
    return digest[:32], digest[32:48]


def build_run_request(
    run: WorkflowRun,
    service_name: str,
    traces: Iterable[tuple[str, list[Span], set[str]]],
    skip_first: bool = False,
    calls: Mapping[str, list[ToolCall]] | None = None,
) -> ExportTraceServiceRequest:
    """Join the traces of one workflow run into one trace under a workflow span.

    Each trace comes with its node name and the span IDs that were sent before.
    """
    trace_id, first_id = run_ids(run)
    request, scope = _new_request(service_name)
    traces = sorted(traces, key=lambda item: item[1][0].start)
    if not skip_first:
        user = next((_plain(main_span(t[1]).attributes.get("user.id")) for t in traces), "")
        attributes = {
            "x-session-id": run.run_id,
            "chat.username": user,
            "iftracer.span.kind": "workflow",
            "iftracer.entity.name": service_name,
            "workflow.run.status": run.status,
            "error": "" if run.status == RUN_SUCCEEDED else "true",
        }
        ended = run.ended or run.started
        first = Span(
            trace_id=trace_id,
            span_id=first_id,
            parent_id="",
            name=service_name,
            start=run.started,
            duration_ms=(ended - run.started).total_seconds() * 1000,
            success=run.status == RUN_SUCCEEDED,
        )
        _add_span(scope, first, {key: value for key, value in attributes.items() if value})
    for node, spans, sent in traces:
        main = main_span(spans)
        tokens = estimate_tokens(spans, main, calls or {})
        for span in spans:
            if span.span_id in sent or span.name == OUTPUT_MESSAGES:
                continue
            attributes = _attributes(span, main, tokens)
            attributes["x-session-id"] = run.run_id
            attributes["microsoft.trace_id"] = span.trace_id
            name = span.name
            if span is main:
                name = attributes.setdefault("agent.display_name", node)
                attributes["workflow.node.name"] = node
            moved = replace(
                span, trace_id=trace_id, parent_id=span.parent_id or first_id, name=name
            )
            _add_span(scope, moved, attributes)
    return request


def span_count(request: ExportTraceServiceRequest) -> int:
    return sum(
        len(scope.spans)
        for resource in request.resource_spans
        for scope in resource.scope_spans
    )


def describe(request: ExportTraceServiceRequest) -> dict[str, Any]:
    """A readable form of the request, for the dry run."""
    resource = request.resource_spans[0]
    return {
        "resource": {a.key: a.value.string_value for a in resource.resource.attributes},
        "spans": [
            {
                "traceId": span.trace_id.hex(),
                "spanId": span.span_id.hex(),
                "parentSpanId": span.parent_span_id.hex(),
                "name": span.name,
                "startTimeUnixNano": span.start_time_unix_nano,
                "endTimeUnixNano": span.end_time_unix_nano,
                "attributes": {a.key: a.value.string_value for a in span.attributes},
            }
            for span in resource.scope_spans[0].spans
        ],
    }
