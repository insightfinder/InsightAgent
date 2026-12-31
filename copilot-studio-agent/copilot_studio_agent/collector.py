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
from .microsoft import Agent, MicrosoftClient, Span, Workflow, WorkflowRun
from .state import PendingTrace, State
from .transcripts import (
    Transcript,
    all_covered,
    missing_tool_calls,
    parse_transcript,
)
from .transform import (
    build_request,
    build_run_request,
    describe,
    run_ids,
    span_count,
)

log = logging.getLogger(__name__)

FETCH_BATCH = 25
REJECTED_AGENT_STATUS = frozenset({400, 409, 422})
NO_ACCESS_STATUS = frozenset({403, 404})
INLINE_AGENT_CHANNEL = "Workflow Agents"
WORKFLOW_CHANNELS = frozenset({INLINE_AGENT_CHANNEL, "Autonomous"})
RUN_LOOKBACK = timedelta(days=1)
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
        self._workflows: dict[str, Workflow] | None = None
        self._finished_runs: dict[tuple[str, str], WorkflowRun] = {}
        self._no_access: set[str] = set()
        self._transcripts: dict[str, Transcript | None] = {}
        if state.cursor() is None:
            state.set_cursor(config.collector.start_time or now())

    def run_once(self) -> bool:
        """Run one cycle. The steps are independent, so one failure does not stop the rest."""
        healthy = True
        steps = [("read agents", self.sync_agents)]
        if self._config.collector.workflows:
            steps.append(("read workflows", self.sync_workflows))
        steps += [("read traces", self.find_traces), ("send traces", self.send_traces)]
        for name, step in steps:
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
        self._register_all(agents, previous)

    def sync_workflows(self) -> None:
        workflows = {w.agent.bot_id: w for w in self._microsoft.list_workflows()}
        previous, self._workflows = self._workflows or {}, workflows
        found = workflows.keys() - previous.keys()
        if found:
            log.info("found %d workflow(s) not seen since start", len(found))
        self._register_all(
            {key: workflow.agent for key, workflow in workflows.items()},
            {key: workflow.agent for key, workflow in previous.items()},
        )

    def _register_all(
        self, agents: dict[str, Agent], previous: dict[str, Agent]
    ) -> None:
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
            known_ids = self._agents.keys() | (self._workflows or {}).keys()
            return DRY_RUN_TARGET if bot_id in known_ids else None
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
            return (
                "no workflow run was found for it"
                if self._config.collector.workflows
                else "its agent was created inside a workflow"
            )
        return None

    def _is_complete(self, trace: PendingTrace, now: datetime) -> bool:
        quiet = (now - trace.summary.newest).total_seconds()
        if quiet < self._config.collector.settle_seconds:
            return False
        return (
            trace.summary.has_root
            or quiet >= self._config.collector.root_wait_seconds
        )

    def _waits_for_transcript(self, trace: PendingTrace, now: datetime) -> bool:
        """Agents made inside a workflow have no transcript."""
        summary = trace.summary
        limit = self._config.collector.transcript_wait_seconds
        return (
            (now - summary.newest).total_seconds() < limit
            and bool(summary.agent_name and summary.conversation_id)
            and summary.channel != INLINE_AGENT_CHANNEL
            and summary.environment_id == self._config.microsoft.environment_id
            and not self._state.sent_spans(summary.trace_id)
        )

    def _read_transcripts(self, pending: list[PendingTrace]) -> None:
        """Keep the transcripts of the pending traces. A failure is tried again later."""
        if not self._config.collector.transcript_wait_seconds or not pending:
            self._transcripts = {}
            return
        prefixes = tuple(
            f"{trace.summary.conversation_id}_"
            for trace in pending
            if trace.summary.conversation_id
        )
        try:
            rows = self._microsoft.list_transcripts(
                min(trace.summary.started for trace in pending)
            )
            rows = [row for row in rows if row.name.startswith(prefixes)]
            known = {row.transcript_id for row in rows}
            for transcript_id in self._transcripts.keys() - known:
                del self._transcripts[transcript_id]
            for row in rows:
                if row.transcript_id not in self._transcripts:
                    content = self._microsoft.read_transcript(row.transcript_id)
                    self._transcripts[row.transcript_id] = parse_transcript(row, content)
        except (HttpError, ValueError) as error:
            log.error("cannot read transcripts: %s", error)

    def _transcripts_of(self, trace: PendingTrace) -> list[Transcript]:
        """The transcripts of the conversation, also those of the agents it called."""
        prefix = f"{trace.summary.conversation_id}_"
        return [
            transcript
            for transcript in self._transcripts.values()
            if transcript and transcript.name.startswith(prefix)
        ]

    def _has_transcripts(
        self, trace: PendingTrace, now: datetime, spans: list[Span] | None = None
    ) -> bool:
        if not self._waits_for_transcript(trace, now):
            return True
        found = self._transcripts_of(trace)
        return bool(found) and (spans is None or all_covered(spans, found))

    def send_traces(self) -> None:
        now = self._now()
        due: list[tuple[PendingTrace, Target]] = []
        waiting = 0
        waiting_transcript = 0
        pending = self._state.pending()
        self._read_transcripts(pending)
        held: set[str] = set()
        if self._config.collector.workflows:
            held = self._send_runs(pending, now)
        for trace in pending:
            if trace.summary.trace_id in held:
                continue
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
            if not self._has_transcripts(trace, now):
                waiting_transcript += 1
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
                if not self._has_transcripts(trace, now, spans.get(trace_id, [])):
                    waiting_transcript += 1
                    continue
                try:
                    self._send(trace, target, spans.get(trace_id, []))
                except ExportError as error:
                    log.error("cannot send trace %s, will retry: %s", trace_id, error)
                except Exception:
                    log.exception("cannot convert trace %s, will retry", trace_id)
        if waiting_transcript:
            log.info("%d trace(s) wait for their transcript", waiting_transcript)

    def _runs(
        self, candidates: list[PendingTrace]
    ) -> tuple[list[WorkflowRun], bool]:
        """Return the runs these traces can belong to, and if every run was read."""
        if self._workflows is None:
            return [], False
        started = [trace.summary.started for trace in candidates]
        since = min(started) - RUN_LOOKBACK
        runs: list[WorkflowRun] = []
        complete = True
        finished: dict[tuple[str, str], WorkflowRun] = {}
        for workflow_id, workflow in self._workflows.items():
            try:
                for run in self._microsoft.list_runs(workflow_id, since):
                    if run.started > max(started):
                        continue
                    key = (workflow_id, run.run_id)
                    known = self._finished_runs.get(key)
                    run = known or self._microsoft.read_run(workflow, run.run_id)
                    if run.ended:
                        finished[key] = run
                    runs.append(run)
                self._no_access.discard(workflow_id)
            except HttpError as error:
                if error.status not in NO_ACCESS_STATUS:
                    complete = False
                    log.error("cannot read runs of workflow %s: %s", workflow_id, error)
                elif workflow_id not in self._no_access:
                    self._no_access.add(workflow_id)
                    log.warning("no access to workflow %s: %s", workflow_id, error)
        self._finished_runs = finished
        return runs, complete

    def _send_runs(self, pending: list[PendingTrace], now: datetime) -> set[str]:
        """Send finished workflow runs. Return the traces that others must not touch."""
        candidates = [
            trace
            for trace in pending
            if trace.summary.channel in WORKFLOW_CHANNELS
            and trace.summary.environment_id == self._config.microsoft.environment_id
            and not self._is_expired(trace, now)
        ]
        if not candidates:
            return set()
        runs, complete = self._runs(candidates)
        by_conversation = {
            conversation: (run, node.name)
            for run in runs
            for node in run.nodes
            for conversation in node.conversation_ids
        }
        limit = self._config.collector.root_wait_seconds
        held: set[str] = set()
        members: dict[tuple[str, str], list[tuple[str, PendingTrace]]] = {}
        for trace in candidates:
            summary = trace.summary
            match = by_conversation.get(summary.conversation_id)
            if match:
                run, node = match
                members.setdefault((run.workflow_id, run.run_id), []).append((node, trace))
                held.add(summary.trace_id)
                continue
            running = any(
                run.ended is None and run.started <= summary.started for run in runs
            )
            inline = summary.channel == INLINE_AGENT_CHANNEL
            recent = (now - trace.first_seen).total_seconds() < limit
            if not complete or running or inline and (recent or self._no_access):
                held.add(summary.trace_id)
        waiting = len(held) - sum(len(found) for found in members.values())
        for run in runs:
            found = members.get((run.workflow_id, run.run_id))
            if not found:
                continue
            target = self._target(run.workflow_id)
            if target is None or not self._run_is_complete(run, found, now):
                waiting += len(found)
                continue
            try:
                self._send_run(run, found, target)
            except ExportError as error:
                log.error("cannot send workflow run %s, will retry: %s", run.run_id, error)
            except Exception as error:
                expected = isinstance(error, HttpError)
                log.error(
                    "cannot send workflow run %s, will retry: %s",
                    run.run_id,
                    error,
                    exc_info=not expected,
                )
        if waiting:
            log.info("%d trace(s) wait for their workflow run", waiting)
        return held

    def _run_is_complete(
        self, run: WorkflowRun, found: list[tuple[str, PendingTrace]], now: datetime
    ) -> bool:
        if run.ended is None:
            return False
        if not all(
            self._is_complete(trace, now) and self._has_transcripts(trace, now)
            for _, trace in found
        ):
            return False
        arrived = {trace.summary.conversation_id for _, trace in found}
        if all(node.conversation_ids & arrived for node in run.nodes):
            return True
        waited = (now - run.ended).total_seconds()
        return waited >= self._config.collector.root_wait_seconds

    def _send_run(
        self, run: WorkflowRun, found: list[tuple[str, PendingTrace]], target: Target
    ) -> None:
        spans = self._microsoft.fetch_spans(
            [trace.summary.trace_id for _, trace in found],
            min(trace.summary.started for _, trace in found),
        )
        traces = []
        calls = {}
        for node, trace in found:
            trace_id = trace.summary.trace_id
            if not spans.get(trace_id):
                log.warning("trace %s has no spans to read, trying again later", trace_id)
                return
            if not self._has_transcripts(trace, self._now(), spans[trace_id]):
                log.info("workflow run %s waits for a transcript", run.run_id)
                return
            calls.update(
                missing_tool_calls(spans[trace_id], self._transcripts_of(trace))
            )
            sent = self._state.sent_spans(trace_id)
            traces.append((node, spans[trace_id], sent))
        run_trace_id, first_span_id = run_ids(run)
        assert self._workflows is not None
        request = build_run_request(
            run,
            self._workflows[run.workflow_id].agent.name,
            traces,
            skip_first=first_span_id in self._state.sent_spans(run_trace_id),
            calls=calls,
        )
        count = span_count(request)
        if count and self._exporter is None:
            _print("workflow run", {"target": asdict(target), **describe(request)})
        elif count:
            self._exporter.export(request, target)
            log.info(
                "sent workflow run %s as trace %s, %d agent trace(s), %d span(s)",
                run.run_id,
                run_trace_id,
                len(found),
                count,
            )
        now = self._now()
        self._state.finish(run_trace_id, {first_span_id}, now)
        for _, trace in found:
            trace_id = trace.summary.trace_id
            done = trace.summary.span_ids | {span.span_id for span in spans[trace_id]}
            self._state.finish(trace_id, done, now)

    def _send(self, trace: PendingTrace, target: Target, spans: list[Span]) -> None:
        trace_id = trace.summary.trace_id
        if not spans:
            log.warning("trace %s has no spans to read, trying again later", trace_id)
            return
        agent = self._agents.get(trace.summary.bot_id)
        name = (agent and agent.name) or trace.summary.agent_name
        request = build_request(
            spans,
            service_name=name,
            skip=self._state.sent_spans(trace_id),
            calls=missing_tool_calls(spans, self._transcripts_of(trace)),
        )
        count = span_count(request)
        if count and self._exporter is None:
            _print("trace", {"target": asdict(target), **describe(request)})
        elif count:
            self._exporter.export(request, target)
            log.info("sent trace %s, %d span(s)", trace_id, count)
        done = trace.summary.span_ids | {span.span_id for span in spans}
        self._state.finish(trace_id, done, self._now())
