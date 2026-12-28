import pytest
from helpers import BOT, make_config, raw_config

from copilot_studio_agent.config import ConfigError, parse_config

SECRETS = {"COPILOT_CLIENT_SECRET": "test-secret", "IF_LICENSE_KEY": "test-key"}


def test_defaults_and_secrets_stay_out_of_repr():
    config = make_config()
    assert config.collector.poll_interval_seconds == 60
    assert config.microsoft.dataverse_url == "https://org.example.com"
    assert "test-secret" not in repr(config) and "test-key" not in repr(config)


def test_dry_run_is_the_default_and_needs_no_license_key():
    raw = raw_config()
    del raw["dryRun"]
    config = parse_config(raw, {"COPILOT_CLIENT_SECRET": "test-secret"})
    assert config.dry_run is True


@pytest.mark.parametrize(
    "changes, env, text",
    [
        ({}, {}, "COPILOT_CLIENT_SECRET"),
        ({}, {"COPILOT_CLIENT_SECRET": "x"}, "IF_LICENSE_KEY"),
        ({"dryRun": "false"}, SECRETS, "dryRun"),
        ({"microsoft": {"tenantId": ""}}, SECRETS, "microsoft.tenantId"),
        ({"microsoft": {"dataverseUrl": "http://x"}}, SECRETS, "https://"),
        ({"insightfinder": {"username": ""}}, SECRETS, "insightfinder.username"),
        ({"collector": {"pollIntervalSeconds": 0}}, SECRETS, "at least 1"),
        ({"collector": {"startTime": "yesterday"}}, SECRETS, "startTime"),
        ({"insightfinder": {"staticTargets": {BOT: {"project": "p"}}}}, SECRETS, "system"),
    ],
)
def test_bad_config(changes, env, text):
    with pytest.raises(ConfigError, match=text):
        parse_config(raw_config(**changes), env)
