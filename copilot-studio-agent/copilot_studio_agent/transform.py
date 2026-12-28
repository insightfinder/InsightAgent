from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Iterable

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.proto.trace.v1 import trace_pb2

from .microsoft import Span

log = logging.getLogger(__name__)

SCOPE_NAME = "copilot-studio-agent"
INVOKE_AGENT = "invoke_agent"
EXECUTE_TOOL = "execute_tool"
OUTPUT_MESSAGES = "OutputMessages"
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


def _attributes(span: Span, main: Span) -> dict[str, str]:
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
    result["error"] = "true" if failed else ""
    return {key: value for key, value in result.items() if value}


def build_request(
    spans: list[Span], service_name: str, skip: Iterable[str] = ()
) -> ExportTraceServiceRequest:
    """Convert one complete trace. Spans in skip give context but are not sent."""
    skip = set(skip)
    main = main_span(spans)
    request = ExportTraceServiceRequest()
    resource = request.resource_spans.add()
    attribute = resource.resource.attributes.add()
    attribute.key = "service.name"
    attribute.value.string_value = service_name
    scope = resource.scope_spans.add()
    scope.scope.name = SCOPE_NAME
    for span in spans:
        if span.span_id in skip or span.name == OUTPUT_MESSAGES:
            continue
        start = _nanoseconds(span.start)
        attributes = _attributes(span, main)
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
