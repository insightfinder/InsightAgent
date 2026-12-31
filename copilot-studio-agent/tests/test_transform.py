from helpers import CHILD, ROOT, START, TOOL, TRACE, agent_span, multi_agent_trace, tool_span

from copilot_studio_agent.microsoft import WorkflowRun
from copilot_studio_agent.tokens import count_tokens
from copilot_studio_agent.transform import build_request, build_run_request, message_text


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


def test_tokens_of_a_multi_agent_trace():
    spans = multi_agent_trace()
    values = attributes(build_request(spans, "helpdesk"))
    count = count_tokens
    prompt = count("My VPN drops") + count("check VPN") + count('{"is_error": false}')
    answer = count("Restart it") + count("Done") + count('{"task": "check VPN"}')
    assert values[ROOT]["chat.prompt_tokens"] == str(prompt)
    assert values[ROOT]["chat.completion_tokens"] == str(answer)
    assert values[CHILD]["prompt_tokens"] == str(count("check VPN"))
    assert values[CHILD]["response_tokens"] == str(count("Done"))
    assert values[ROOT]["tokens.estimated"] == values[CHILD]["tokens.estimated"] == "true"
    assert not [k for k in values[TOOL] if "token" in k]
    assert [s for s, v in values.items() if "chat.prompt_tokens" in v] == [ROOT]


def test_tool_tokens_belong_to_the_agent_that_called_the_tool():
    child = agent_span(CHILD, ROOT, "check VPN", "Done", "vpn-agent", "session-2", 8)
    tool = tool_span()
    tool.parent_id = CHILD
    values = attributes(build_request([agent_span(), child, tool], "helpdesk"))
    expected = count_tokens("check VPN") + count_tokens('{"is_error": false}')
    assert values[CHILD]["prompt_tokens"] == str(expected)


def test_count_tokens():
    assert count_tokens("") == 0
    assert count_tokens("How do I reset my Windows password?") == 8
    assert count_tokens("你好") > 0
    assert count_tokens("<|endoftext|>") > 1


def test_each_agent_in_a_workflow_run_has_its_own_tokens():
    run = WorkflowRun("flow", "run", "Succeeded", START, START, ())
    other = agent_span(CHILD, question="check mail", answer="Done", trace="b" * 32)
    traces = [("first", multi_agent_trace()[:1], set()), ("second", [other], set())]
    values = attributes(build_run_request(run, "daily", traces))
    counted = {k: v["chat.prompt_tokens"] for k, v in values.items() if "chat.prompt_tokens" in v}
    assert counted == {
        ROOT: str(count_tokens("My VPN drops")),
        CHILD: str(count_tokens("check mail")),
    }
