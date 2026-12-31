from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

import yaml

DEFAULT_CONFIG_PATH = "config.yaml"
CONFIG_PATH_ENV = "COPILOT_STUDIO_AGENT_CONFIG"
CLIENT_SECRET_ENV = "COPILOT_CLIENT_SECRET"
LICENSE_KEY_ENV = "IF_LICENSE_KEY"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Target:
    project: str
    system: str


@dataclass(frozen=True)
class MicrosoftConfig:
    tenant_id: str
    client_id: str
    client_secret: str = field(repr=False)
    environment_id: str
    dataverse_url: str
    app_insights_app_id: str


@dataclass(frozen=True)
class InsightFinderConfig:
    url: str
    agent_api_path: str
    username: str
    license_key: str = field(repr=False)
    static_targets: Mapping[str, Target]


@dataclass(frozen=True)
class TraceServerConfig:
    endpoint: str
    insecure: bool
    timeout_seconds: float
    retries: int


@dataclass(frozen=True)
class CollectorConfig:
    poll_interval_seconds: float
    overlap_seconds: float
    settle_seconds: float
    root_wait_seconds: float
    max_hold_hours: float
    transcript_wait_seconds: float
    workflows: bool
    start_time: datetime | None
    state_file: str


@dataclass(frozen=True)
class Config:
    log_level: str
    dry_run: bool
    microsoft: MicrosoftConfig
    insightfinder: InsightFinderConfig
    trace_server: TraceServerConfig
    collector: CollectorConfig


def _section(raw: Mapping[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name) or {}
    if not isinstance(value, dict):
        raise ConfigError(f"'{name}' must be a mapping")
    return value


def _required(section: Mapping[str, Any], name: str, key: str) -> str:
    value = str(section.get(key) or "").strip()
    if not value:
        raise ConfigError(f"{name}.{key} is required")
    return value


def _bool(section: Mapping[str, Any], key: str, default: bool) -> bool:
    value = section.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"'{key}' must be true or false")
    return value


def _number(
    section: Mapping[str, Any], name: str, key: str, default: float, minimum: float
) -> float:
    try:
        value = float(section.get(key, default))
    except (TypeError, ValueError):
        raise ConfigError(f"{name}.{key} must be a number") from None
    if not value >= minimum:
        raise ConfigError(f"{name}.{key} must be at least {minimum:g}")
    return value


def _start_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = (
            value
            if isinstance(value, datetime)
            else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        )
    except ValueError:
        raise ConfigError("collector.startTime must be an ISO 8601 time") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _targets(raw: Any) -> dict[str, Target]:
    if not isinstance(raw or {}, dict):
        raise ConfigError("insightfinder.staticTargets must be a mapping")
    targets = {}
    for bot_id, entry in (raw or {}).items():
        name = f"insightfinder.staticTargets.{bot_id}"
        if not isinstance(entry, dict):
            raise ConfigError(f"'{name}' must be a mapping")
        targets[str(bot_id).lower()] = Target(
            project=_required(entry, name, "project"),
            system=_required(entry, name, "system"),
        )
    return targets


def parse_config(raw: Any, env: Mapping[str, str]) -> Config:
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a mapping")

    dry_run = _bool(raw, "dryRun", True)
    secret = env.get(CLIENT_SECRET_ENV, "").strip()
    if not secret:
        raise ConfigError(f"environment variable {CLIENT_SECRET_ENV} is required")
    license_key = env.get(LICENSE_KEY_ENV, "").strip()
    if not license_key and not dry_run:
        raise ConfigError(f"environment variable {LICENSE_KEY_ENV} is required")

    ms = _section(raw, "microsoft")
    microsoft = MicrosoftConfig(
        tenant_id=_required(ms, "microsoft", "tenantId"),
        client_id=_required(ms, "microsoft", "clientId"),
        client_secret=secret,
        environment_id=_required(ms, "microsoft", "environmentId").lower(),
        dataverse_url=_required(ms, "microsoft", "dataverseUrl").rstrip("/"),
        app_insights_app_id=_required(ms, "microsoft", "appInsightsAppId"),
    )

    if_raw = _section(raw, "insightfinder")
    insightfinder = InsightFinderConfig(
        url=_required(if_raw, "insightfinder", "url").rstrip("/"),
        agent_api_path="/"
        + str(if_raw.get("agentApiPath") or "/if/external-agent").lstrip("/"),
        username=(
            str(if_raw.get("username") or "")
            if dry_run
            else _required(if_raw, "insightfinder", "username")
        ),
        license_key=license_key,
        static_targets=_targets(if_raw.get("staticTargets")),
    )
    for name, url in (
        ("microsoft.dataverseUrl", microsoft.dataverse_url),
        ("insightfinder.url", insightfinder.url),
    ):
        if not url.startswith("https://"):
            raise ConfigError(f"{name} must start with https://")

    ts = _section(raw, "traceServer")
    trace_server = TraceServerConfig(
        endpoint=_required(ts, "traceServer", "endpoint"),
        insecure=_bool(ts, "insecure", False),
        timeout_seconds=_number(ts, "traceServer", "timeoutSeconds", 30, 1),
        retries=int(_number(ts, "traceServer", "retries", 3, 0)),
    )

    col = _section(raw, "collector")
    collector = CollectorConfig(
        poll_interval_seconds=_number(col, "collector", "pollIntervalSeconds", 60, 1),
        overlap_seconds=_number(col, "collector", "overlapSeconds", 120, 0),
        settle_seconds=_number(col, "collector", "settleSeconds", 60, 0),
        root_wait_seconds=_number(col, "collector", "rootWaitSeconds", 900, 0),
        max_hold_hours=_number(col, "collector", "maxHoldHours", 168, 1),
        transcript_wait_seconds=_number(
            col, "collector", "transcriptWaitSeconds", 0, 0
        ),
        workflows=_bool(col, "workflows", False),
        start_time=_start_time(col.get("startTime")),
        state_file=str(col.get("stateFile") or "/data/state.db"),
    )

    return Config(
        log_level=str(raw.get("logLevel") or "info"),
        dry_run=dry_run,
        microsoft=microsoft,
        insightfinder=insightfinder,
        trace_server=trace_server,
        collector=collector,
    )


def load_config(path: str | None = None) -> Config:
    path = path or os.environ.get(CONFIG_PATH_ENV) or DEFAULT_CONFIG_PATH
    try:
        with open(path, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
    except OSError as error:
        raise ConfigError(f"cannot read config file {path}: {error}") from error
    except yaml.YAMLError as error:
        raise ConfigError(f"config file {path} is not valid YAML: {error}") from error
    return parse_config(raw, os.environ)
