from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Protocol

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)

from .aw import AgentApi
from .config import Config, Target
from .exporter import ExportError
from .http import HttpError
from .microsoft import Agent, MicrosoftClient, Span
from .state import PendingTrace, State
from .transform import build_request, describe, span_count

log = logging.getLogger(__name__)

FETCH_BATCH = 25
REJECTED_AGENT_STATUS = frozenset({400, 409, 422})
DRY_RUN_TARGET = Target(project="<returned by AW>", system="<returned by AW>")


class Exporter(Protocol):
    def export(self, request: ExportTraceServiceRequest, target: Target) -> None: ...


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _print(kind: str, content: dict[str, Any]) -> None:
    print(json.dumps({"dryRun": kind, **content}, ensure_ascii=False, indent=2))


class Collector:
    def __init__(
        self,
        config: Config,
        microsoft: MicrosoftClient,
        agent_api: AgentApi,
        exporter: Exporter | None,
        state: State,
        now: Callable[[], datetime] = _utc_now,
    ):
        self._config = config
        self._microsoft = microsoft
        self._agent_api = agent_api
        self._exporter = exporter
        self._state = state
        self._now = now
        self._agents: dict[str, Agent] = {}
        if state.cursor() is None:
            state.set_cursor(config.collector.start_time or now())

    def run_once(self) -> bool:
        """Run one cycle. The steps are independent, so one failure does not stop the rest."""
        healthy = True
        for name, step in (
            ("read agents", self.sync_agents),
            ("read traces", self.find_traces),
            ("send traces", self.send_traces),
        ):
            try:
                step()
            except Exception as error:
                healthy = False
                expected = isinstance(error, HttpError)
                log.error("cannot %s: %s", name, error, exc_info=not expected)
        return healthy

    def sync_agents(self) -> None:
        agents = {agent.bot_id: agent for agent in self._microsoft.list_agents()}
        for bot_id in self._agents.keys() - agents.keys():
            log.info("agent %s is gone from Copilot Studio", bot_id)
        found = agents.keys() - self._agents.keys()
        if found:
            log.info("found %d agent(s) not seen since start", len(found))
        previous, self._agents = self._agents, agents
        for agent in agents.values():
            if agent.bot_id in self._config.insightfinder.static_targets:
                continue
            if self._config.dry_run:
                if previous.get(agent.bot_id) != agent:
                    _print("agent", {"request": self._agent_api.body(agent)})
            elif not self._register(agent):
                break

    def _register(self, agent: Agent) -> bool:
        """Return False when the API itself is failing, so the rest can wait."""
        details = json.dumps(asdict(agent), sort_keys=True)
        known = self._state.agent(agent.bot_id)
        if known and known.details == details:
            return True
        try:
            target = self._agent_api.register(agent)
        except HttpError as error:
            log.error("cannot register agent %s: %s", agent.bot_id, error)
            return error.status in REJECTED_AGENT_STATUS
        if target is None:
            log.info("agent %s is not ready yet", agent.bot_id)
            return True
        self._state.save_agent(agent.bot_id, details, target)
        log.info("agent %s is ready, project %s", agent.bot_id, target.project)
        return True

    def find_traces(self) -> None:
        now = self._now()
        cursor = self._state.cursor() or now
        overlap = timedelta(seconds=self._config.collector.overlap_seconds)
        traces = self._microsoft.changed_traces(cursor - overlap)
        added = self._state.record_changes(traces, max(now, cursor), now)
        if added:
            log.info("found %d new or changed trace(s)", added)

    def _target(self, bot_id: str) -> Target | None:
        static = self._config.insightfinder.static_targets.get(bot_id)
        if static:
            return static
        if self._config.dry_run:
            return DRY_RUN_TARGET if bot_id in self._agents else None
        known = self._state.agent(bot_id)
        return known.target if known else None

    def _is_expired(self, trace: PendingTrace, now: datetime) -> bool:
        limit = timedelta(hours=self._config.collector.max_hold_hours)
        return now - trace.first_seen > limit

    def _skip_reason(self, trace: PendingTrace) -> str | None:
        summary = trace.summary
        if not summary.bot_id:
            return "it has no agent ID"
        if summary.environment_id != self._config.microsoft.environment_id:
            return "it is from another environment"
        if not summary.agent_name:
            return "its agent was created inside a workflow"
        return None

    def _is_complete(self, trace: PendingTrace, now: datetime) -> bool:
        quiet = (now - trace.summary.newest).total_seconds()
        if quiet < self._config.collector.settle_seconds:
            return False
        return (
            trace.summary.has_root
            or quiet >= self._config.collector.root_wait_seconds
        )

    def send_traces(self) -> None:
        now = self._now()
        due: list[tuple[PendingTrace, Target]] = []
        waiting = 0
        for trace in self._state.pending():
            if not self._is_complete(trace, now):
                continue
            trace_id = trace.summary.trace_id
            reason = self._skip_reason(trace)
            if reason:
                log.info("skipping trace %s: %s", trace_id, reason)
            elif self._is_expired(trace, now):
                log.warning("dropping trace %s, it could not be sent in time", trace_id)
            if reason or self._is_expired(trace, now):
                self._state.finish(trace_id, trace.summary.span_ids, now)
                continue
            target = self._target(trace.summary.bot_id)
            if target is None:
                waiting += 1
                continue
            due.append((trace, target))
        if waiting:
            log.info("%d trace(s) wait for their agent to be ready", waiting)

        for index in range(0, len(due), FETCH_BATCH):
            batch = due[index : index + FETCH_BATCH]
            spans = self._microsoft.fetch_spans(
                [trace.summary.trace_id for trace, _ in batch],
                min(trace.summary.started for trace, _ in batch),
            )
            for trace, target in batch:
                trace_id = trace.summary.trace_id
                try:
                    self._send(trace, target, spans.get(trace_id, []))
                except ExportError as error:
                    log.error("cannot send trace %s, will retry: %s", trace_id, error)
                except Exception:
                    log.exception("cannot convert trace %s, will retry", trace_id)

    def _send(self, trace: PendingTrace, target: Target, spans: list[Span]) -> None:
        trace_id = trace.summary.trace_id
        if not spans:
            log.warning("trace %s has no spans to read, trying again later", trace_id)
            return
        agent = self._agents.get(trace.summary.bot_id)
        name = (agent and agent.name) or trace.summary.agent_name
        request = build_request(
            spans, service_name=name, skip=self._state.sent_spans(trace_id)
        )
        count = span_count(request)
        if count and self._exporter is None:
            _print("trace", {"target": asdict(target), **describe(request)})
        elif count:
            self._exporter.export(request, target)
            log.info("sent trace %s, %d span(s)", trace_id, count)
        done = trace.summary.span_ids | {span.span_id for span in spans}
        self._state.finish(trace_id, done, self._now())
