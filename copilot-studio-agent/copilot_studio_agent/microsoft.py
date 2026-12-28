from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

import requests

from .config import MicrosoftConfig
from .http import HttpError, request_json

LOGIN_URL = "https://login.microsoftonline.com"
APP_INSIGHTS_URL = "https://api.applicationinsights.io"
AGENT_COLUMNS = "botid,name,createdon,publishedon,_createdby_value,agentsoftdeletedon"
FORMATTED = "OData.Community.Display.V1.FormattedValue"
TOKEN_MARGIN_SECONDS = 300
LOOKBACK = timedelta(days=1)

TRACE_ID = re.compile(r"[0-9a-f]{32}")
SPAN_ID = re.compile(r"[0-9a-f]{16}")

CHANGED_TRACES_QUERY = """\
let changed = dependencies
| where timestamp > datetime({since})
| where ingestion_time() > datetime({cursor})
| where name != "OutputMessages"
| distinct operation_Id;
dependencies
| where timestamp > datetime({since})
| where operation_Id in (changed)
| extend ingested = ingestion_time()
| extend root = isempty(operation_ParentId) or operation_ParentId == operation_Id
| extend platform_id = tostring(customDimensions["microsoft.a365.agent.platform.id"])
| extend agent_name = tostring(customDimensions["gen_ai.agent.name"])
| summarize started = min(timestamp), newest = max(ingested),
    span_ids = make_set(id, 100000), has_root = max(toint(root)),
    (first_seen, first_platform_id, first_agent_name) = arg_min(timestamp, platform_id, agent_name),
    root_platform_id = take_anyif(platform_id, root),
    root_agent_name = take_anyif(agent_name, root)
    by operation_Id
| project operation_Id, started, newest, span_ids, has_root,
    platform_id = iff(has_root == 1, root_platform_id, first_platform_id),
    agent_name = iff(has_root == 1, root_agent_name, first_agent_name)
"""

SPANS_QUERY = """\
dependencies
| where timestamp > datetime({since})
| where operation_Id in ({trace_ids})
| project timestamp, operation_Id, id, operation_ParentId, name, success, duration,
    customDimensions
"""

CONTENT_QUERY = """\
genAIContent
| where timestamp > datetime({since})
| where operation_Id in ({trace_ids})
| project operation_Id, id, inputMessages, outputMessages, toolCallArguments, toolCallResult
"""


@dataclass(frozen=True)
class Agent:
    bot_id: str
    name: str
    created_by: str | None = None
    created_time: str | None = None
    last_published_time: str | None = None


@dataclass(frozen=True)
class TraceSummary:
    trace_id: str
    started: datetime
    newest: datetime
    span_ids: frozenset[str]
    has_root: bool
    environment_id: str
    bot_id: str
    agent_name: str


@dataclass
class Span:
    trace_id: str
    span_id: str
    parent_id: str
    name: str
    start: datetime
    duration_ms: float
    success: bool
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def is_root(self) -> bool:
        return not self.parent_id


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def kql_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def split_platform_id(value: str) -> tuple[str, str]:
    """Split '<environment ID>_<botid>'."""
    environment_id, _, bot_id = (value or "").lower().rpartition("_")
    return environment_id, bot_id


class TokenProvider:
    def __init__(
        self,
        config: MicrosoftConfig,
        session: requests.Session,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._config = config
        self._session = session
        self._clock = clock
        self._tokens: dict[str, tuple[str, float]] = {}

    def get(self, resource: str) -> str:
        token, expires = self._tokens.get(resource, ("", 0.0))
        if token and self._clock() < expires:
            return token
        body = request_json(
            self._session,
            "POST",
            f"{LOGIN_URL}/{self._config.tenant_id}/oauth2/v2.0/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self._config.client_id,
                "client_secret": self._config.client_secret,
                "scope": f"{resource}/.default",
            },
        )
        token = body["access_token"]
        lifetime = float(body.get("expires_in", 3600))
        self._tokens[resource] = (
            token,
            self._clock() + max(lifetime - TOKEN_MARGIN_SECONDS, 0),
        )
        return token

    def forget(self, resource: str) -> None:
        self._tokens.pop(resource, None)


class MicrosoftClient:
    def __init__(
        self,
        config: MicrosoftConfig,
        session: requests.Session | None = None,
        tokens: TokenProvider | None = None,
    ):
        self._config = config
        self._session = session or requests.Session()
        self._tokens = tokens or TokenProvider(config, self._session)

    def _call(self, resource: str, method: str, url: str, **kwargs: Any) -> Any:
        headers = kwargs.pop("headers", {})
        for last in (False, True):
            token = self._tokens.get(resource)
            try:
                return request_json(
                    self._session,
                    method,
                    url,
                    headers={"Authorization": f"Bearer {token}", **headers},
                    **kwargs,
                )
            except HttpError as error:
                if error.status != 401 or last:
                    raise
                self._tokens.forget(resource)
        raise AssertionError("unreachable")

    def list_agents(self) -> list[Agent]:
        base = self._config.dataverse_url
        url = f"{base}/api/data/v9.2/bots?$select={AGENT_COLUMNS}"
        agents = []
        while url:
            if not url.startswith(f"{base}/"):
                raise HttpError("Dataverse returned a next page on another host")
            page = self._call(
                base,
                "GET",
                url,
                headers={
                    "Accept": "application/json",
                    "Prefer": f'odata.include-annotations="{FORMATTED}"',
                },
            )
            for row in page["value"]:
                if row.get("agentsoftdeletedon"):
                    continue
                agents.append(
                    Agent(
                        bot_id=row["botid"].lower(),
                        name=row.get("name") or "",
                        created_by=row.get(f"_createdby_value@{FORMATTED}"),
                        created_time=row.get("createdon"),
                        last_published_time=row.get("publishedon"),
                    )
                )
            url = page.get("@odata.nextLink")
        return agents

    def _query(self, query: str) -> list[dict[str, Any]]:
        body = self._call(
            APP_INSIGHTS_URL,
            "POST",
            f"{APP_INSIGHTS_URL}/v1/apps/{self._config.app_insights_app_id}/query",
            json={"query": query},
        )
        if body.get("error"):
            raise HttpError(
                f"Application Insights returned a partial result: "
                f"{json.dumps(body['error'])[:300]}"
            )
        table = body["tables"][0]
        columns = [column["name"] for column in table["columns"]]
        return [dict(zip(columns, row)) for row in table["rows"]]

    def changed_traces(self, cursor: datetime) -> list[TraceSummary]:
        """Return every trace that got a new span after the cursor, by arrival time."""
        rows = self._query(
            CHANGED_TRACES_QUERY.format(
                since=kql_time(cursor - LOOKBACK), cursor=kql_time(cursor)
            )
        )
        traces = []
        for row in rows:
            if not TRACE_ID.fullmatch(row["operation_Id"]):
                continue
            span_ids = row["span_ids"]
            if isinstance(span_ids, str):
                span_ids = json.loads(span_ids)
            environment_id, bot_id = split_platform_id(row["platform_id"])
            traces.append(
                TraceSummary(
                    trace_id=row["operation_Id"],
                    started=parse_time(row["started"]),
                    newest=parse_time(row["newest"]),
                    span_ids=frozenset(span_ids),
                    has_root=bool(row["has_root"]),
                    environment_id=environment_id,
                    bot_id=bot_id,
                    agent_name=row["agent_name"] or "",
                )
            )
        return traces

    def fetch_spans(
        self, trace_ids: Iterable[str], started: datetime
    ) -> dict[str, list[Span]]:
        """Return the complete traces, oldest span first."""
        trace_ids = list(trace_ids)
        if not all(TRACE_ID.fullmatch(trace_id) for trace_id in trace_ids):
            raise ValueError("invalid trace ID")
        arguments = {
            "since": kql_time(started - LOOKBACK),
            "trace_ids": ", ".join(f'"{trace_id}"' for trace_id in trace_ids),
        }
        rows = self._query(SPANS_QUERY.format(**arguments))
        content = {
            (row["operation_Id"], row["id"]): row
            for row in self._query(CONTENT_QUERY.format(**arguments))
        }
        traces: dict[str, dict[str, Span]] = {}
        for row in rows:
            if not SPAN_ID.fullmatch(row["id"]):
                continue
            span = _span(row, content.get((row["operation_Id"], row["id"]), {}))
            traces.setdefault(span.trace_id, {})[span.span_id] = span
        return {
            trace_id: sorted(spans.values(), key=lambda s: (s.start, not s.is_root))
            for trace_id, spans in traces.items()
        }


def _span(row: dict[str, Any], content: dict[str, Any]) -> Span:
    attributes = row["customDimensions"] or {}
    if isinstance(attributes, str):
        attributes = json.loads(attributes)
    attributes = dict(attributes)
    for key, column in (
        ("gen_ai.input.messages", "inputMessages"),
        ("gen_ai.output.messages", "outputMessages"),
        ("gen_ai.tool.call.arguments", "toolCallArguments"),
        ("gen_ai.tool.call.result", "toolCallResult"),
    ):
        if content.get(column):
            attributes[key] = content[column]
    parent_id = row["operation_ParentId"] or ""
    return Span(
        trace_id=row["operation_Id"],
        span_id=row["id"],
        parent_id="" if parent_id == row["operation_Id"] else parent_id,
        name=row["name"],
        start=parse_time(row["timestamp"]),
        duration_ms=float(row["duration"] or 0),
        success=str(row["success"]).lower() != "false",
        attributes=attributes,
    )
