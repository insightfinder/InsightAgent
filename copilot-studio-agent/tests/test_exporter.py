from concurrent import futures

import grpc
import pytest
from helpers import agent_span, make_config
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2_grpc import (
    TraceServiceServicer,
    add_TraceServiceServicer_to_server,
)

from copilot_studio_agent import exporter
from copilot_studio_agent.config import Target
from copilot_studio_agent.transform import build_request


class Server(TraceServiceServicer):
    def __init__(self, failures, code):
        self.failures, self.code, self.calls = failures, code, []

    def Export(self, request, context):
        self.calls.append((request, dict(context.invocation_metadata())))
        if len(self.calls) <= self.failures:
            context.abort(self.code, "test failure")
        return ExportTraceServiceResponse()


@pytest.fixture
def start(monkeypatch):
    monkeypatch.setattr(exporter.time, "sleep", lambda _: None)
    running = []

    def run(failures=0, code=grpc.StatusCode.UNAVAILABLE):
        service = Server(failures, code)
        server = grpc.server(futures.ThreadPoolExecutor(2))
        add_TraceServiceServicer_to_server(service, server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        settings = {"endpoint": f"127.0.0.1:{port}", "insecure": True, "retries": 2}
        client = exporter.OtlpExporter(
            make_config(traceServer=settings).trace_server, "demo", "test-key"
        )
        running.append((server, client))
        return service, client

    yield run
    for server, client in running:
        client.close()
        server.stop(None)


def test_headers_and_retry(start):
    service, client = start(failures=2)
    request = build_request([agent_span()], "helpdesk")
    client.export(request, Target("project", "system"))
    received, metadata = service.calls[-1]
    assert len(service.calls) == 3 and received == request
    assert metadata["ifuser"] == "demo" and metadata["iflicensekey"] == "test-key"
    assert metadata["ifproject"] == "project" and metadata["ifsystem"] == "system"


def test_permanent_error_is_not_retried(start):
    service, client = start(failures=9, code=grpc.StatusCode.INVALID_ARGUMENT)
    with pytest.raises(exporter.ExportError, match="INVALID_ARGUMENT"):
        client.export(build_request([agent_span()], "x"), Target("p", "s"))
    assert len(service.calls) == 1
