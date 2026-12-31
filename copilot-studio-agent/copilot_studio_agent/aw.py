from __future__ import annotations

import logging

import requests

from .config import InsightFinderConfig, Target
from .http import HttpError, request_json
from .microsoft import Agent

log = logging.getLogger(__name__)

SOURCE = "copilot-studio"


class AgentApi:
    """Tells AI WatchTower about an agent and returns where its traces go."""

    def __init__(
        self,
        config: InsightFinderConfig,
        environment_id: str,
        session: requests.Session | None = None,
    ):
        self._config = config
        self._environment_id = environment_id
        self._session = session or requests.Session()

    def body(self, agent: Agent) -> dict[str, str | None]:
        return {
            "source": SOURCE,
            "environmentId": self._environment_id,
            "agentId": agent.bot_id,
            "name": agent.name,
            "createdBy": agent.created_by,
            "createdTime": agent.created_time,
            "lastPublishedTime": agent.last_published_time,
        }

    def register(self, agent: Agent) -> Target | None:
        """Return the trace target, or None while AI WatchTower is still setting it up."""
        answer = request_json(
            self._session,
            "POST",
            self._config.url + self._config.agent_api_path,
            json=self.body(agent),
            headers={
                "X-License-Key": self._config.license_key,
                "X-User-Name": self._config.username,
            },
        )
        status = answer.get("status") if isinstance(answer, dict) else None
        if status == "PENDING":
            return None
        if status == "READY" and answer.get("ifproject") and answer.get("ifsystem"):
            return Target(project=answer["ifproject"], system=answer["ifsystem"])
        raise HttpError(f"unexpected answer from the agent API, status {status!r}")
