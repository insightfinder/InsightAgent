from helpers import CHILD, ROOT, TOOL, TRACE, agent_span, multi_agent_trace, tool_span

from copilot_studio_agent.transform import build_request, message_text


def attributes(request):
    return {
        span.span_id.hex(): {a.key: a.value.string_value for a in span.attributes}
        for span in request.resource_spans[0].scope_spans[0].spans
    }


def test_multi_agent_trace():
    request = build_request(multi_agent_trace(), "helpdesk")
    resource = request.resource_spans[0]
    assert resource.resource.attributes[0].key == "service.name"
    assert resource.resource.attributes[0].value.string_value == "helpdesk"
    root, tool, child = resource.scope_spans[0].spans
    assert root.trace_id.hex() == TRACE
    assert root.parent_span_id == b""
    assert tool.parent_span_id.hex() == ROOT and child.parent_span_id.hex() == TOOL
    assert {span.kind for span in (root, tool, child)} == {1}
    assert root.start_time_unix_nano == 1798010063295000000
    assert root.end_time_unix_nano - root.start_time_unix_nano == 39257166100

    values = attributes(request)
    assert values[ROOT]["chat.prompt"] == "My VPN drops"
    assert values[ROOT]["chat.response"] == "Restart it"
    assert values[ROOT]["agent.display_name"] == "helpdesk"
    assert values[TOOL]["iftracer.span.kind"] == "tool"
    assert values[TOOL]["tool.name"] == "vpn-agent"
    assert values[TOOL]["tool.args"] == '{"task": "check VPN"}'
    assert "tool.is_error" not in values[TOOL]
    assert {v["x-session-id"] for v in values.values()} == {"session-1"}
    assert "chat.prompt" not in values[CHILD]


def test_personal_data_and_chat_id_are_not_sent():
    text = str(build_request(multi_agent_trace(), "helpdesk"))
    for value in ("user@example.com", "Example User", "203.0.113.10", "chat.id"):
        assert value not in text
    assert "user-guid" in text


def test_tool_error_from_result_and_from_status():
    for tool in (tool_span('{"is_error": true}'), tool_span(success=False)):
        request = build_request([agent_span(), tool], "helpdesk")
        values = attributes(request)
        assert values[TOOL]["tool.is_error"] == "true"
        assert values[TOOL]["error"] == "true"
        assert "error" not in values[ROOT]


def test_late_span_keeps_the_session_of_the_first_span():
    values = attributes(build_request(multi_agent_trace(), "helpdesk", skip={ROOT, TOOL}))
    assert list(values) == [CHILD]
    assert values[CHILD]["x-session-id"] == "session-1"


def test_trace_without_first_span_still_has_a_prompt():
    spans = multi_agent_trace()[1:]
    assert attributes(build_request(spans, "x"))[CHILD]["chat.prompt"] == "check VPN"


def test_message_text():
    assert message_text(None, "user") == ""
    assert message_text('[{"role": "user", "par', "user") == '[{"role": "user", "par'
    mixed = [
        {"role": "system", "parts": [{"type": "text", "content": "hidden"}]},
        {"role": "user", "parts": [{"type": "image"}, {"type": "text", "content": "你好"}]},
    ]
    assert message_text(mixed, "user") == "你好"
