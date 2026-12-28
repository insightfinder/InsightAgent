from __future__ import annotations

import logging
import time

import grpc
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2_grpc import (
    TraceServiceStub,
)

from .config import Target, TraceServerConfig

log = logging.getLogger(__name__)

RETRYABLE_CODES = frozenset(
    {grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED}
)
MAX_MESSAGE_BYTES = 16 * 1024 * 1024


class ExportError(Exception):
    pass


class OtlpExporter:
    """Sends traces to TraceServer.

    TraceServer answers OK even when it later rejects the license key or the
    project, so a successful export does not prove that the trace was stored.
    """

    def __init__(self, config: TraceServerConfig, username: str, license_key: str):
        self._config = config
        self._username = username
        self._license_key = license_key
        options = [
            ("grpc.max_send_message_length", MAX_MESSAGE_BYTES),
            ("grpc.max_receive_message_length", MAX_MESSAGE_BYTES),
        ]
        self._channel = (
            grpc.insecure_channel(config.endpoint, options=options)
            if config.insecure
            else grpc.secure_channel(
                config.endpoint, grpc.ssl_channel_credentials(), options=options
            )
        )
        self._stub = TraceServiceStub(self._channel)

    def export(self, request: ExportTraceServiceRequest, target: Target) -> None:
        metadata = (
            ("ifuser", self._username),
            ("iflicensekey", self._license_key),
            ("ifproject", target.project),
            ("ifsystem", target.system),
        )
        attempts = self._config.retries + 1
        for attempt in range(1, attempts + 1):
            try:
                self._stub.Export(
                    request, timeout=self._config.timeout_seconds, metadata=metadata
                )
                return
            except grpc.RpcError as error:
                code = error.code()
                if code not in RETRYABLE_CODES or attempt == attempts:
                    raise ExportError(f"{code.name}: {error.details()}") from error
                delay = min(0.5 * 2 ** (attempt - 1), 5.0)
                log.warning("export failed with %s, retrying in %.1fs", code.name, delay)
                time.sleep(delay)

    def close(self) -> None:
        self._channel.close()
