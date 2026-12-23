#!/usr/bin/env python3
"""
Terraform Configuration Generator for InsightFinder Projects (CLI Version)
Generates Terraform configuration from InsightFinder API raw data.

Usage:
    # Project only
    python generate_terraform_cli.py --settings settings.json --keywords keywords.json --output output.tf

    # Project + system-level settings
    python3 generate_terraform_cli.py --settings sample_settings.json --keywords sample_keywords.json \
        --system-name "Citizen Cane Demo System (STG)" \
        --kb-global sample_kb_global.json \
        --kb-incident-prediction sample_kb_incident_prediction.json \
        --notifications sample_notifications.json \
        --output output.tf
"""

import json
import re
import sys
import argparse
from pathlib import Path


def parse_project_settings(settings_json_str):
    """Parse the nested JSON string from settingList."""
    settings = json.loads(settings_json_str)
    return settings.get('DATA', {})


def format_terraform_value(value):
    """Format a Python value for Terraform syntax."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    elif isinstance(value, str):
        # Escape special characters
        escaped = value.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
        return f'"{escaped}"'
    elif isinstance(value, (int, float)):
        return str(value)
    elif isinstance(value, dict):
        return f'jsonencode({json.dumps(value)})'
    elif isinstance(value, list):
        return f'jsonencode({json.dumps(value)})'
    elif value is None:
        return '""'
    else:
        return str(value)


def _ensure_keyword_trailing_equals(keyword_str):
    """Ensure each ' AND '-separated field in a keyword string ends with '='.

    e.g. "alert->error->name" -> "alert->error->name="
         "alert->core->status=active AND alert->core->summary" ->
         "alert->core->status=active AND alert->core->summary="
    Segments that already contain '=' are left untouched.
    """
    if not keyword_str:
        return keyword_str
    parts = keyword_str.split(" AND ")
    parts = [part if "=" in part else part + "=" for part in parts]
    return " AND ".join(parts)


def _fix_log_label_keywords(obj):
    """Recursively fix 'keyword' string fields within a log label structure."""
    if isinstance(obj, dict):
        return {
            k: (_ensure_keyword_trailing_equals(v) if k == "keyword" and isinstance(v, str)
                else _fix_log_label_keywords(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_fix_log_label_keywords(item) for item in obj]
    return obj


def convert_keywords_to_log_labels(keywords_data):
    """Convert keywords JSON to log_label_settings format."""
    log_labels = []
    
    # Map keyword types to label types
    keyword_type_mapping = {
            "whitelist":                       "whitelist",
			"trainingWhitelist":               "trainingWhitelist",
			"trainingBlacklistLabels":         "blacklist",
			"featurelist":                     "featurelist",
			"incidentlist":                    "incidentlist",
			"triagelist":                      "triagelist",
			"patternNameLabels":               "patternName",
			"patternSignatureLabels":          "patternSignature",
			"patternMatchRegexLabels":         "patternMatchRegex",
			"patternIgnoreRegexLabels":        "patternIgnoreRegex",
			"customActionLabels":              "customAction",
			"logEventIDLabels":                "logEventID",
			"logSeverityLabels":               "logSeverity",
			"logStatusCodeLabels":             "logStatusCode",
			"alertEventTypeLabels":            "alertEventType",
			"anomalyFeatureLabels":            "anomalyFeature",
			"dataFilterLabels":                "dataFilter",
			"instanceNameLabels":              "instanceName",
			"dataQualityCheckLabels":          "dataQualityCheck",
			"incidentFieldVerificationLabels": "incidentFieldVerification",
			"incidentPriorityLabels":          "incidentPriority",
			"extractionBlacklist":             "extractionBlacklist",
			"rareEventEscalationExclusionLabels": "rareEventEscalationExclusion",
    }
    
    for keyword_type, label_type in keyword_type_mapping.items():
        if keyword_type in keywords_data and keywords_data[keyword_type]:
            log_labels.append({
                'label_type': label_type,
                'log_label_string': _fix_log_label_keywords(keywords_data[keyword_type])
            })
    
    return log_labels


def convert_json_keys_to_terraform(json_keys_data, summary_settings=None, metafield_settings=None, dampening_field_settings=None, notification_settings=None, service_now_notification_settings=None):
    """Convert JSON keys data to json_key_settings format for Terraform.

    Args:
        json_keys_data: List of dicts with jsonKey and type
        summary_settings: List of field names to mark as summary
        metafield_settings: List of field names to mark as metafield
        dampening_field_settings: List of field names to mark as dampening field
        notification_settings: Dict mapping field name -> {selected, displayName} from API
        service_now_notification_settings: Dict mapping field name -> {selected, displayName} for ServiceNow

    Returns:
        List of formatted terraform json_key_settings
    """
    json_key_settings = []
    summary_set = set(summary_settings) if summary_settings else set()
    metafield_set = set(metafield_settings) if metafield_settings else set()
    dampening_field_set = set(dampening_field_settings) if dampening_field_settings else set()
    notification_map = notification_settings if isinstance(notification_settings, dict) else {}
    sn_notification_map = service_now_notification_settings if isinstance(service_now_notification_settings, dict) else {}

    if not isinstance(json_keys_data, list):
        return json_key_settings

    for key_item in json_keys_data:
        json_key = key_item.get('jsonKey') or key_item.get('json_key')
        key_type = key_item.get('type', 'string')

        if json_key:
            notif_entry = notification_map.get(json_key)
            notif_selected = bool(notif_entry and notif_entry.get('selected'))
            notif_display_name = notif_entry.get('displayName', '') if notif_entry else ''

            sn_notif_entry = sn_notification_map.get(json_key)
            sn_notif_selected = bool(sn_notif_entry and sn_notif_entry.get('selected'))
            sn_notif_display_name = sn_notif_entry.get('displayName', '') if sn_notif_entry else ''

            setting = {
                'json_key': json_key,
                'type': key_type,
                'summary_setting': json_key in summary_set,
                'metafield_setting': json_key in metafield_set,
                'dampening_field_setting': json_key in dampening_field_set,
                'notification_setting': notif_selected,
                'notification_setting_display_name': notif_display_name,
                'service_now_notification_setting': sn_notif_selected,
                'service_now_notification_setting_display_name': sn_notif_display_name,
            }
            json_key_settings.append(setting)

    json_key_settings.sort(key=lambda x: x['json_key'])
    return json_key_settings


# incidentResolutionSetting API key -> incident_resolution_setting attribute
INCIDENT_RESOLUTION_FIELDS = [
    ('enabled', 'enabled'),
    ('coreIdPath', 'core_id_path'),
    ('coreStatusPath', 'core_status_path'),
    ('activeStatus', 'active_status'),
    ('resolvedStatus', 'resolved_status'),
    ('lookbackWindowMins', 'lookback_window_mins'),
]


def generate_incident_resolution_setting_hcl(settings_data):
    """Build incident_resolution_setting = {...} HCL lines from project settings.

    The provider requires every nested attribute once the block is set, so the
    block is only emitted when the API returns all of them.
    """
    irs = settings_data.get('incidentResolutionSetting')
    if not isinstance(irs, dict) or any(irs.get(k) is None for k, _ in INCIDENT_RESOLUTION_FIELDS):
        return []

    lines = ['', '  incident_resolution_setting = {']
    for api_key, tf_key in INCIDENT_RESOLUTION_FIELDS:
        value = irs[api_key]
        if api_key == 'lookbackWindowMins':
            value = int(value)
        lines.append(f'    {tf_key:<20} = {format_terraform_value(value)}')
    lines.append('  }')
    return lines


def _sn_safe_name(account, service_host):
    """Generate a safe Terraform resource/variable name suffix from account and service host."""
    try:
        from urllib.parse import urlparse
        parsed = urlparse(service_host)
        host_part = parsed.netloc or parsed.path
    except Exception:
        host_part = service_host
    combined = f"{account}_{host_part}"
    return re.sub(r'[^a-z0-9_]', '_', combined.lower())


def _parse_project_configs(raw: dict) -> dict:
    """Convert a raw projectConfigs dict from the API into a normalised Python dict."""
    result = {}
    for project_name, pc in raw.items():
        if not isinstance(pc, dict):
            continue
        result[project_name] = {
            "enable_ticket_creation": bool(pc.get("enableTicketCreation", False)),
            "enable_ticket_update": bool(pc.get("enableTicketUpdate", False)),
            "enable_incident_consolidation_info_update": bool(
                pc.get("enableIncidentConsolidationInfoUpdate", False)
            ),
            "enable_incident_resolve_update": bool(pc.get("enableIncidentResolveUpdate", False)),
            "enable_incident_field_sync": bool(pc.get("enableIncidentFieldSync", False)),
            "enable_metric_value_update": bool(pc.get("enableMetricValueUpdate", False)),
            "enable_ticket_state_sync": bool(pc.get("enableTicketStateSync", False)),
            "configuration_item": pc.get("configurationItem", ""),
        }
    return result


def _hcl_regex_str(s: str) -> str:
    """Quote a regex as an HCL string literal. Unlike the plain quote-escaping used
    elsewhere, backslashes (\\d, \\b) and template sequences (${, %{) must be escaped
    too, or HCL rejects / interpolates them."""
    escaped = (str(s).replace('\\', '\\\\').replace('"', '\\"')
               .replace('${', '$${').replace('%{', '%%{'))
    return f'"{escaped}"'


def _parse_resolution_code_rules(raw) -> list:
    """Convert a raw resolutionCodeRules list from the API into a normalised list of dicts."""
    result = []
    if not isinstance(raw, list):
        return result
    for rule in raw:
        if not isinstance(rule, dict):
            continue
        result.append({
            "pattern": rule.get("pattern", ""),
            "outcome": rule.get("outcome", ""),
        })
    return result


def _parse_servicenow_entry(entry):
    """Parse a single ServiceNow entry from extServiceAllInfo API response.

    Returns a dict with normalized fields, or None if the entry is invalid.
    """
    account = entry.get("account", "")
    service_host = entry.get("service_host", "")
    if not account or not service_host:
        return None

    config = {
        "account": account,
        "service_host": service_host,
        "password": entry.get("password", ""),
        "proxy": entry.get("proxy", ""),
        "app_id": entry.get("appId", ""),
        "app_key": entry.get("appKey", ""),
        "system_ids": [],
        "system_names": [],
        "options": [],
        "content_option": [],
        "service_now_field": entry.get("serviceNowField", ""),
        "service_now_llm_recommendation_field": entry.get("serviceNowLLMRecommendationField", ""),
        "content_source": entry.get("contentSource", ""),
        "trigger_window_in_mills": 0,
        "enable_feedback_collect": bool(entry.get("enableServiceNowFeedbackCollect", False)),
        "ticket_created_by_source_key": entry.get("ticketCreatedBySourceKey", ""),
        "ticket_created_by_source_value": entry.get("ticketCreatedBySourceValue", ""),
        "configuration_item": entry.get("configurationItem", ""),
        "department_id": "",
        "project_configs": {},
        "table_mapping": {},
        "resolution_code_rules": [],
        "enable_resolution_notes_learning": bool(entry.get("enableResolutionNotesLearning", False)),
        # The root-level regexes are the backend defaults, not stored values — the
        # stored ones are read from the configs JSON below, so an unset regex stays
        # unset in Terraform instead of pinning the backend default.
        "resolution_notes_skip_regex": "",
        "resolution_notes_pattern_strip_regex": "",
    }

    # Parse projectConfigs from root level
    root_project_configs = entry.get("projectConfigs")
    if isinstance(root_project_configs, dict):
        config["project_configs"] = _parse_project_configs(root_project_configs)

    # Parse resolutionCodeRules from root level
    root_resolution_code_rules = entry.get("resolutionCodeRules")
    if isinstance(root_resolution_code_rules, list):
        config["resolution_code_rules"] = _parse_resolution_code_rules(root_resolution_code_rules)

    # Parse options JSON array string
    options_str = entry.get("options", "")
    if options_str:
        try:
            config["options"] = json.loads(options_str)
        except (json.JSONDecodeError, TypeError):
            pass

    # Parse configs JSON string for systemIds, contentOption, triggerWindowInMills
    configs_str = entry.get("configs", "")
    if configs_str:
        try:
            configs = json.loads(configs_str)
            config["system_ids"] = [str(sid) for sid in configs.get("systemIds", [])]
            config["content_option"] = [str(co) for co in configs.get("contentOption", [])]
            if not config["service_now_field"]:
                config["service_now_field"] = configs.get("serviceNowField", "")
            if not config["service_now_llm_recommendation_field"]:
                config["service_now_llm_recommendation_field"] = configs.get("serviceNowLLMRecommendationField", "")
            if not config["content_source"]:
                config["content_source"] = configs.get("contentSource", "")
            trigger = configs.get("triggerWindowInMills", 0)
            if trigger:
                config["trigger_window_in_mills"] = int(float(trigger))
            # enableFeedbackCollect in configs only fills in if root-level was absent/false
            if not config["enable_feedback_collect"]:
                config["enable_feedback_collect"] = bool(configs.get("enableFeedbackCollect", False))
            if not config["ticket_created_by_source_key"]:
                config["ticket_created_by_source_key"] = configs.get("ticketCreatedBySourceKey", "")
            if not config["ticket_created_by_source_value"]:
                config["ticket_created_by_source_value"] = configs.get("ticketCreatedBySourceValue", "")
            if not config["configuration_item"]:
                config["configuration_item"] = configs.get("configurationItem", "")
            if not config["department_id"]:
                config["department_id"] = configs.get("departmentId", "")
            # Fall back to projectConfigs from configs JSON if not found at root level
            if not config["project_configs"]:
                pc_raw = configs.get("projectConfigs")
                if isinstance(pc_raw, dict):
                    config["project_configs"] = _parse_project_configs(pc_raw)
            # Fall back to resolutionCodeRules from configs JSON if not found at root level
            if not config["resolution_code_rules"]:
                rr_raw = configs.get("resolutionCodeRules")
                if isinstance(rr_raw, list):
                    config["resolution_code_rules"] = _parse_resolution_code_rules(rr_raw)
            if not config["enable_resolution_notes_learning"]:
                config["enable_resolution_notes_learning"] = bool(configs.get("enableResolutionNotesLearning", False))
            config["resolution_notes_skip_regex"] = configs.get("resolutionNotesSkipRegex") or ""
            config["resolution_notes_pattern_strip_regex"] = configs.get("resolutionNotesPatternStripRegex") or ""
        except (json.JSONDecodeError, TypeError, ValueError):
            pass

    # Parse tableMapping array of [projectName, tableName] pairs
    table_mapping_raw = entry.get("tableMapping", [])
    if isinstance(table_mapping_raw, list):
        for row in table_mapping_raw:
            if isinstance(row, list) and len(row) == 2:
                config["table_mapping"][str(row[0])] = str(row[1])

    # Determine auth type from appId/appKey presence
    config["auth_type"] = "oauth" if (config["app_id"] and config["app_key"]) else "basic"

    return config


def generate_servicenow_env_config(sn_entries, include_provider=True, base_url="",
                                   use_vars=False, system_id_to_name=None):
    """Generate Terraform configuration for insightfinder_servicenow resources.

    One resource block is generated per entry. This is an environment-level resource,
    not tied to any specific system.

    Args:
        sn_entries: List of parsed ServiceNow config dicts (from _parse_servicenow_entry).
        include_provider: Whether to include terraform/provider blocks.
        base_url: InsightFinder base URL (used in provider block when include_provider=True).
        use_vars: If True, sensitive fields (password, app_key) reference Terraform variables
                  named var.sn_<safe_name>_password / var.sn_<safe_name>_app_key.
                  If False, outputs empty strings with TODO comments.
        system_id_to_name: Optional dict mapping system IDs to display names. When provided,
                           system_ids are resolved to names for the system_names attribute.

    Returns:
        HCL string for all insightfinder_servicenow resources.
    """
    if not sn_entries:
        return ""

    if system_id_to_name is None:
        system_id_to_name = {}

    lines = []

    if include_provider:
        lines += [
            'terraform {',
            '  required_providers {',
            '    insightfinder = {',
            '      source  = "insightfinder/insightfinder"',
            '      version = ">= 1.6.1"',
            '    }',
            '  }',
            '}',
            '',
            'provider "insightfinder" {',
            f'  base_url = "{base_url}"',
            '}',
            '',
        ]

    for config in sn_entries:
        account = config["account"]
        service_host = config["service_host"]
        safe_name = _sn_safe_name(account, service_host)
        var_prefix = f"sn_{safe_name}"

        # Resolve system names: prefer pre-resolved names, then look up by ID, then fall back to ID
        system_names = list(config.get("system_names", []))
        if not system_names:
            system_names = [system_id_to_name.get(sid, sid) for sid in config.get("system_ids", [])]

        lines.append(f'resource "insightfinder_servicenow" "{safe_name}" {{')
        lines.append(f'  account      = "{account}"')
        lines.append(f'  service_host = "{service_host}"')

        if use_vars:
            lines.append(f'  password     = var.{var_prefix}_password')
        else:
            lines.append(f'  password     = ""  # TODO: set password for {account} @ {service_host}')

        lines.append(f'  auth_type    = "{config["auth_type"]}"')

        if config.get("app_id"):
            if use_vars:
                lines.append(f'  app_id       = var.{var_prefix}_app_id')
            else:
                lines.append(f'  app_id       = ""  # TODO: set app_id for {account} @ {service_host}')
        if config.get("app_key"):
            if use_vars:
                lines.append(f'  app_key      = var.{var_prefix}_app_key')
            else:
                lines.append(f'  app_key      = ""  # TODO: set app_key for {account} @ {service_host}')

        proxy = config.get("proxy", "")
        escaped_proxy = proxy.replace('"', '\\"')
        lines.append(f'  proxy        = "{escaped_proxy}"')
        lines.append('')

        if system_names:
            names_json = json.dumps(system_names)
            lines.append(f'  system_names = {names_json}')
        elif config.get("system_ids"):
            ids_comment = ", ".join(f'"{sid}"' for sid in config["system_ids"])
            lines.append(f'  # TODO: replace system IDs with display names: {ids_comment}')
            lines.append(f'  system_names = []')

        if config.get("options"):
            lines.append(f'  options        = {json.dumps(config["options"])}')

        if config.get("content_option"):
            lines.append(f'  content_option = {json.dumps(config["content_option"])}')

        if config.get("service_now_field"):
            escaped = config["service_now_field"].replace('"', '\\"')
            lines.append(f'  service_now_field = "{escaped}"')

        if config.get("service_now_llm_recommendation_field"):
            escaped = config["service_now_llm_recommendation_field"].replace('"', '\\"')
            lines.append(f'  service_now_llm_recommendation_field = "{escaped}"')

        if config.get("content_source"):
            escaped = config["content_source"].replace('"', '\\"')
            lines.append(f'  content_source = "{escaped}"')

        if config.get("trigger_window_in_mills"):
            lines.append(f'  trigger_window_in_mills = {config["trigger_window_in_mills"]}')

        lines.append(f'  enable_feedback_collect = {str(config.get("enable_feedback_collect", False)).lower()}')

        if config.get("ticket_created_by_source_key"):
            escaped = config["ticket_created_by_source_key"].replace('"', '\\"')
            lines.append(f'  ticket_created_by_source_key   = "{escaped}"')
        if config.get("ticket_created_by_source_value"):
            escaped = config["ticket_created_by_source_value"].replace('"', '\\"')
            lines.append(f'  ticket_created_by_source_value = "{escaped}"')
        ci = config.get("configuration_item", "")
        lines.append(f'  configuration_item             = "{ci.replace(chr(34), chr(92)+chr(34))}"')
        if config.get("department_id"):
            dept_id = config["department_id"].replace('"', '\\"')
            lines.append(f'  department_id                  = "{dept_id}"')

        if config.get("project_configs"):
            lines.append('  project_configs = {')
            for proj_name, pc in config["project_configs"].items():
                proj_e = proj_name.replace('"', '\\"')
                lines.append(f'    "{proj_e}" = {{')
                lines.append(f'      enable_ticket_creation                    = {str(pc["enable_ticket_creation"]).lower()}')
                lines.append(f'      enable_ticket_update                      = {str(pc["enable_ticket_update"]).lower()}')
                lines.append(f'      enable_incident_consolidation_info_update = {str(pc["enable_incident_consolidation_info_update"]).lower()}')
                lines.append(f'      enable_incident_resolve_update            = {str(pc["enable_incident_resolve_update"]).lower()}')
                lines.append(f'      enable_incident_field_sync                = {str(pc.get("enable_incident_field_sync", False)).lower()}')
                lines.append(f'      enable_metric_value_update                = {str(pc.get("enable_metric_value_update", False)).lower()}')
                lines.append(f'      enable_ticket_state_sync                  = {str(pc.get("enable_ticket_state_sync", False)).lower()}')
                ci_e = pc.get("configuration_item", "").replace('"', '\\"')
                lines.append(f'      configuration_item                        = "{ci_e}"')
                lines.append('    }')
            lines.append('  }')

        if config.get("table_mapping"):
            lines.append('  table_mapping = {')
            for project, table in config["table_mapping"].items():
                proj_e = project.replace('"', '\\"')
                table_e = table.replace('"', '\\"')
                lines.append(f'    "{proj_e}" = "{table_e}"')
            lines.append('  }')

        if config.get("resolution_code_rules"):
            lines.append('  resolution_code_rules = [')
            for rule in config["resolution_code_rules"]:
                pattern_e = rule.get("pattern", "").replace('"', '\\"')
                outcome_e = rule.get("outcome", "").replace('"', '\\"')
                lines.append('    {')
                lines.append(f'      pattern = "{pattern_e}"')
                lines.append(f'      outcome = "{outcome_e}"')
                lines.append('    },')
            lines.append('  ]')

        lines.append(f'  enable_resolution_notes_learning = {str(config.get("enable_resolution_notes_learning", False)).lower()}')
        if config.get("resolution_notes_skip_regex"):
            lines.append(f'  resolution_notes_skip_regex          = {_hcl_regex_str(config["resolution_notes_skip_regex"])}')
        if config.get("resolution_notes_pattern_strip_regex"):
            lines.append(f'  resolution_notes_pattern_strip_regex = {_hcl_regex_str(config["resolution_notes_pattern_strip_regex"])}')

        lines.append('}')
        lines.append('')

    return '\n'.join(lines)


def _slack_safe_name(account, channel_name):
    """Generate a safe Terraform resource/variable name suffix from a Slack account ID and channel."""
    short_account = (account or "")[:8]
    combined = f"{short_account}_{channel_name or 'channel'}"
    return re.sub(r'[^a-z0-9_]', '_', combined.lower())


def _parse_slack_project_configs(raw) -> list:
    """Convert a raw projectConfigs array from the Slack API into a normalised list of dicts."""
    result = []
    if not isinstance(raw, list):
        return result
    for pc in raw:
        if not isinstance(pc, dict):
            continue
        options_raw = pc.get("options")
        levels_raw = pc.get("priorityLevels")
        entry = {
            "project_name": pc.get("projectName", ""),
            "channel": pc.get("channel", ""),
            "webhook": pc.get("webhook", ""),
            "options": [str(o) for o in options_raw] if isinstance(options_raw, list) else [],
            "enable_consolidation_info_update": bool(pc.get("enableConsolidationInfoUpdate", False)),
            "priority_levels": [int(float(l)) for l in levels_raw] if isinstance(levels_raw, list) else [],
            "rule": None,
        }
        rule = pc.get("rule")
        if isinstance(rule, dict):
            entry["rule"] = {
                "type": rule.get("type", ""),
                "keyword": rule.get("keyword", ""),
            }
        result.append(entry)
    return result


def _parse_slack_entry(entry):
    """Parse a single Slack entry from extServiceAllInfo API response.

    Returns a dict with normalized fields, or None if the entry is invalid.
    """
    account = entry.get("account", "")
    if not account:
        return None

    config = {
        "account": account,
        "system_id": entry.get("systemId", ""),
        "system_name": "",
        "webhook": entry.get("webHook", ""),
        "channel_name": entry.get("channelName", ""),
        "options": [],
        "project_configs": [],
        "priority_upgrade_channel": "",
        "priority_upgrade_webhook": "",
        "disable_slack_for_non_insightfinder_incidents": False,
    }

    options_str = entry.get("options", "")
    if options_str:
        try:
            config["options"] = json.loads(options_str)
        except (json.JSONDecodeError, TypeError):
            pass

    configs_str = entry.get("configs", "")
    if configs_str:
        try:
            configs = json.loads(configs_str)
            pc_raw = configs.get("projectConfigs")
            if isinstance(pc_raw, list):
                config["project_configs"] = _parse_slack_project_configs(pc_raw)
            config["priority_upgrade_channel"] = configs.get("priorityUpgradeChannel", "")
            config["priority_upgrade_webhook"] = configs.get("priorityUpgradeWebhook", "")
            config["disable_slack_for_non_insightfinder_incidents"] = bool(
                configs.get("disableSlackForNonInsightFinderIncidents", False))
        except (json.JSONDecodeError, TypeError, ValueError):
            pass

    return config


def _hcl_escape_string(value: str) -> str:
    """Escape a Python string for safe embedding in an HCL double-quoted string literal.

    Backslashes must be escaped before quotes, since values such as regex rule
    keywords (e.g. "apple\\s?tv") contain literal backslashes that HCL would
    otherwise interpret as invalid escape sequences.
    """
    return value.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')


def generate_slack_env_config(slack_entries, include_provider=True, base_url="",
                              system_id_to_name=None):
    """Generate Terraform configuration for insightfinder_slack resources.

    One resource block is generated per entry. This is an environment-level resource,
    not tied to any specific project — each entry is its own independent Slack
    integration (webhook + channel) for a single system.

    All values, including webhooks, are inlined directly as literals — no
    Terraform variables are generated for Slack configuration.

    Args:
        slack_entries: List of parsed Slack config dicts (from _parse_slack_entry).
        include_provider: Whether to include terraform/provider blocks.
        base_url: InsightFinder base URL (used in provider block when include_provider=True).
        system_id_to_name: Optional dict mapping system IDs to display names. When provided,
                           system_id is resolved to a name for the system_name attribute.

    Returns:
        HCL string for all insightfinder_slack resources.
    """
    if not slack_entries:
        return ""

    if system_id_to_name is None:
        system_id_to_name = {}

    lines = []

    if include_provider:
        lines += [
            'terraform {',
            '  required_providers {',
            '    insightfinder = {',
            '      source  = "insightfinder/insightfinder"',
            '      version = ">= 1.6.1"',
            '    }',
            '  }',
            '}',
            '',
            'provider "insightfinder" {',
            f'  base_url = "{base_url}"',
            '}',
            '',
        ]

    for config in slack_entries:
        account = config["account"]
        channel_name = config.get("channel_name", "")
        safe_name = _slack_safe_name(account, channel_name)

        system_name = (config.get("system_name")
                       or system_id_to_name.get(config.get("system_id", ""), config.get("system_id", "")))

        lines.append(f'resource "insightfinder_slack" "{safe_name}" {{')

        if system_name:
            escaped = _hcl_escape_string(system_name)
            lines.append(f'  system_name  = "{escaped}"')
        else:
            lines.append(f'  # TODO: could not resolve system name for system ID: {config.get("system_id", "")}')
            lines.append(f'  system_name  = ""')

        webhook_e = _hcl_escape_string(config.get("webhook", ""))
        lines.append(f'  webhook      = "{webhook_e}"')

        channel_e = _hcl_escape_string(channel_name)
        lines.append(f'  channel_name = "{channel_e}"')
        lines.append('')

        if config.get("options"):
            lines.append(f'  options = {json.dumps(config["options"])}')

        if config.get("priority_upgrade_channel"):
            puc_e = _hcl_escape_string(config["priority_upgrade_channel"])
            lines.append(f'  priority_upgrade_channel = "{puc_e}"')
        if config.get("priority_upgrade_webhook"):
            puw_e = _hcl_escape_string(config["priority_upgrade_webhook"])
            lines.append(f'  priority_upgrade_webhook = "{puw_e}"')
        if config.get("disable_slack_for_non_insightfinder_incidents"):
            lines.append('  disable_slack_for_non_insightfinder_incidents = true')

        if config.get("project_configs"):
            lines.append('')
            lines.append('  project_configs = [')
            for pc in config["project_configs"]:
                lines.append('    {')
                proj_e = _hcl_escape_string(pc.get("project_name", ""))
                lines.append(f'      project_name = "{proj_e}"')
                if pc.get("channel"):
                    ch_e = _hcl_escape_string(pc["channel"])
                    lines.append(f'      channel      = "{ch_e}"')
                if pc.get("webhook"):
                    pc_webhook_e = _hcl_escape_string(pc["webhook"])
                    lines.append(f'      webhook      = "{pc_webhook_e}"')
                if pc.get("options"):
                    lines.append(f'      options = {json.dumps(pc["options"])}')
                lines.append(f'      enable_consolidation_info_update = '
                             f'{str(pc.get("enable_consolidation_info_update", False)).lower()}')
                if pc.get("priority_levels"):
                    lines.append(f'      priority_levels = {json.dumps(pc["priority_levels"])}')
                if pc.get("rule"):
                    rule = pc["rule"]
                    lines.append('      rule = {')
                    if rule.get("type"):
                        rtype_e = _hcl_escape_string(rule["type"])
                        lines.append(f'        type    = "{rtype_e}"')
                    if rule.get("keyword"):
                        rkw_e = _hcl_escape_string(rule["keyword"])
                        lines.append(f'        keyword = "{rkw_e}"')
                    lines.append('      }')
                lines.append('    },')
            lines.append('  ]')

        lines.append('}')
        lines.append('')

    return '\n'.join(lines)


def generate_terraform_config(project_name, settings_data, keywords_data, servicenow_data=None,
                              json_keys_data=None, summary_settings=None, metafield_settings=None,
                              dampening_field_settings=None, notification_settings=None,
                              system_name="NBC Stage",
                              base_url="https://nbc.insightfinder.com", include_provider=True):
    """Generate Terraform configuration from project settings and keywords.

    Args:
        project_name: Name of the project
        settings_data: Project settings dictionary
        keywords_data: Keywords configuration
        servicenow_data: ServiceNow settings (optional)
        json_keys_data: JSON key definitions (optional)
        summary_settings: List of fields to include in summary (optional)
        metafield_settings: List of fields to include in metafield (optional)
        dampening_field_settings: List of fields to include in dampening field (optional)
        notification_settings: Dict mapping field name -> {selected, displayName} (optional)
        system_name: System name
        base_url: InsightFinder base URL
        include_provider: Whether to include provider block
    """
    
    # Detect if this is a ServiceNow project
    is_servicenow = servicenow_data is not None
    
    # Extract project creation config
    if is_servicenow:
        project_creation_config = {
            'data_type': 'Log',
            'instance_type': 'ServiceNow',
            'project_cloud_type': 'ServiceNow',
            'insight_agent_type': 'Custom',
            'servicenow_table': '-=-=-=-=-= edit this field -=-=-=-=-= incident or problem'
        }
    else:
        project_creation_config = {
            'data_type': 'Log',
            'instance_type': 'OnPremise',
            'project_cloud_type': 'OnPremise',
            'insight_agent_type': 'Historical'
        }
    
    # Generate log_label_settings
    log_labels = convert_keywords_to_log_labels(keywords_data)
    
    # Generate json_key_settings
    json_key_settings = convert_json_keys_to_terraform(
        json_keys_data or [],
        summary_settings=summary_settings,
        metafield_settings=metafield_settings,
        dampening_field_settings=dampening_field_settings,
        notification_settings=notification_settings,
    )
    
    # Start building the Terraform configuration
    config = []
    
    if include_provider:
        config.append('terraform {')
        config.append('  required_providers {')
        config.append('    insightfinder = {')
        config.append('      source = "insightfinder/insightfinder"')
        config.append('      version = ">= 1.6.1"')
        config.append('    }')
        config.append('  }')
        config.append('}')
        config.append('')
        config.append('provider "insightfinder" {')
        config.append(f'  base_url = "{base_url}"')
        config.append('}')
        config.append('')
    
    # Sanitize project name for resource name
    resource_name = re.sub(r'[^a-z0-9_]', '_', project_name.lower())
    
    config.append(f'resource "insightfinder_project" "{resource_name}" {{')
    config.append(f'  project_name = "{project_name}"')
    config.append(f'  system_name  = "{system_name}"')
    config.append('')
    
    # Project creation config
    config.append('  project_creation_config = {')
    config.append(f'    data_type          = "{project_creation_config["data_type"]}"')
    config.append(f'    instance_type      = "{project_creation_config["instance_type"]}"')
    config.append(f'    project_cloud_type = "{project_creation_config["project_cloud_type"]}"')
    config.append(f'    insight_agent_type = "{project_creation_config["insight_agent_type"]}"')
    if is_servicenow:
        config.append(f'    servicenow_table   = "{project_creation_config["servicenow_table"]}"')
    config.append('  }')
    config.append('')
    
    # Map settings to Terraform attributes
    attribute_mapping = {
        'projectDisplayName': 'project_display_name',
        'projectTimeZone': 'project_time_zone',
        'retentionTime': 'retention_time',
        'UBLRetentionTime': 'ubl_retention_time',
        'alertAverageTime': 'alert_average_time',
        'alertHourlyCost': 'alert_hourly_cost',
        'anomalyDetectionMode': 'anomaly_detection_mode',
        'anomalySamplingInterval': 'anomaly_sampling_interval',
        'avgPerIncidentDowntimeCost': 'avg_per_incident_downtime_cost',
        'baseValueSetting': 'base_value_setting',
        'cValue': 'c_value',
        'causalMinDelay': 'causal_min_delay',
        'causalPredictionSetting': 'causal_prediction_setting',
        'cdfSetting': 'cdf_setting',
        'coldEventThreshold': 'cold_event_threshold',
        'coldNumberLimit': 'cold_number_limit',
        'collectAllRareEventsFlag': 'collect_all_rare_events_flag',
        'componentNameAutoOverwrite': 'component_name_auto_overwrite',
        'customSetting': 'custom_setting',
        'dailyModelSpan': 'daily_model_span',
        'disableLogCompressEvent': 'disable_log_compress_event',
        'disableLogProcessingFlag': 'disable_log_processing_flag',
        'disableModelKeywordStatsCollection': 'disable_model_keyword_stats_collection',
        'emailSetting': 'email_setting',
        'enableAnomalyScoreEscalation': 'enable_anomaly_score_escalation',
        'enableHotEvent': 'enable_hot_event',
        'enableNewAlertEmail': 'enable_new_alert_email',
        'enableStreamDetection': 'enable_stream_detection',
        'escalationAnomalyScoreThreshold': 'escalation_anomaly_score_threshold',
        'featureOutlierSensitivity': 'feature_outlier_sensitivity',
        'featureOutlierThreshold': 'feature_outlier_threshold',
        'hotEventCalmDownPeriod': 'hot_event_calm_down_period',
        'hotEventDetectionMode': 'hot_event_detection_mode',
        'hotEventThreshold': 'hot_event_threshold',
        'hotNumberLimit': 'hot_number_limit',
        'ignoreAnomalyScoreThreshold': 'ignore_anomaly_score_threshold',
        'ignoreInstanceForKB': 'ignore_instance_for_kb',
        'incidentPredictionEventLimit': 'incident_prediction_event_limit',
        'incidentPredictionWindow': 'incident_prediction_window',
        'incidentPriorityByAnomalyScoreSetting': 'incident_priority_by_anomaly_score_setting',
        'incidentPriorityCapSetting': 'incident_priority_cap_setting',
        'incidentRelationSearchWindow': 'incident_relation_search_window',
        'instanceConvertFlag': 'instance_convert_flag',
        'instanceDownEnable': 'instance_down_enable',
        'instanceGroupingUpdate': 'instance_grouping_update',
        'isEdgeBrain': 'is_edge_brain',
        'isGroupingByInstance': 'is_grouping_by_instance',
        'isTracePrompt': 'is_trace_prompt',
        'keywordFeatureNumber': 'keyword_feature_number',
        'keywordSetting': 'keyword_setting',
        'largeProject': 'large_project',
        'llmEvaluationSetting': 'llm_evaluation_setting',
        'logAnomalyEventBaseScore': 'log_anomaly_event_base_score',
        'logDetectionMinCount': 'log_detection_min_count',
        'logDetectionSize': 'log_detection_size',
        'logPatternLimitLevel': 'log_pattern_limit_level',
        'logToLogSettingList': 'log_to_log_setting_list',
        'logToMetricInstanceAggregation': 'log_to_metric_instance_aggregation',
        'automaticHistoricalLogProcessing': 'automatic_historical_log_processing',
        'maxLogModelSize': 'max_log_model_size',
        'maxWebHookRequestSize': 'max_web_hook_request_size',
        'maximumDetectionWaitTime': 'maximum_detection_wait_time',
        'maximumRootCauseResultSize': 'maximum_root_cause_result_size',
        'maximumThreads': 'maximum_threads',
        'minIncidentPredictionWindow': 'min_incident_prediction_window',
        'minValidModelSpan': 'min_valid_model_span',
        'modelKeywordSegmentK': 'model_keyword_segment_k',
        'modelKeywordSetting': 'model_keyword_setting',
        'modelMatchThreshold': 'model_match_threshold',
        'multiHopSearchLevel': 'multi_hop_search_level',
        'multiHopSearchLimit': 'multi_hop_search_limit',
        'multiLineFlag': 'multi_line_flag',
        'newAlertFlag': 'new_alert_flag',
        'newPatternNumberLimit': 'new_pattern_number_limit',
        'newPatternRange': 'new_pattern_range',
        'nlpFlag': 'nlp_flag',
        'normalEventCausalFlag': 'normal_event_causal_flag',
        'pValue': 'p_value',
        'predictionCountThreshold': 'prediction_count_threshold',
        'predictionProbabilityThreshold': 'prediction_probability_threshold',
        'predictionRuleActiveCondition': 'prediction_rule_active_condition',
        'predictionRuleActiveThreshold': 'prediction_rule_active_threshold',
        'predictionRuleFalsePositiveThreshold': 'prediction_rule_false_positive_threshold',
        'predictionRuleInactiveThreshold': 'prediction_rule_inactive_threshold',
        'prettyJsonConvertorFlag': 'pretty_json_convertor_flag',
        'projectModelFlag': 'project_model_flag',
        'proxy': 'proxy',
        'rareAnomalyType': 'rare_anomaly_type',
        'rareEventAlertThresholds': 'rare_event_alert_thresholds',
        'rareEventAutoIncidentFlag': 'rare_event_auto_incident_flag',
        'rareNumberLimit': 'rare_number_limit',
        'rootCauseCountThreshold': 'root_cause_count_threshold',
        'rootCauseLogMessageSearchRange': 'root_cause_log_message_search_range',
        'rootCauseProbabilityThreshold': 'root_cause_probability_threshold',
        'rootCauseRankSetting': 'root_cause_rank_setting',
        'samplingInterval': 'sampling_interval',
        'sharedUsernames': 'shared_usernames',
        'showInstanceDown': 'show_instance_down',
        'similaritySensitivity': 'similarity_sensitivity',
        'trainingFilter': 'training_filter',
        'webhookAlertDampening': 'webhook_alert_dampening',
        'webhookBlackListSetStr': 'webhook_black_list_set_str',
        'webhookCriticalKeywordSetStr': 'webhook_critical_keyword_set_str',
        'webhookHeaderList': 'webhook_header_list',
        'webhookTypeSetStr': 'webhook_type_set_str',
        'webhookUrl': 'webhook_url',
        'whitelistNumberLimit': 'whitelist_number_limit',
        'zoneNameKey': 'zone_name_key',
    }
    
    # Add all mapped attributes
    for api_key, tf_key in attribute_mapping.items():
        if api_key in settings_data:
            value = settings_data[api_key]
            # For emailSetting: ensure awSeverityLevel is always present, defaulting to "Major"
            if api_key == 'emailSetting' and isinstance(value, dict):
                if 'awSeverityLevel' not in value:
                    value = dict(value)  # shallow copy to avoid mutating original
                    value['awSeverityLevel'] = 'Major'
            formatted_value = format_terraform_value(value)
            config.append(f'  {tf_key} = {formatted_value}')

    if 'componentNameAutoOverwrite' not in settings_data:
        config.append('  component_name_auto_overwrite = true')

    config.extend(generate_incident_resolution_setting_hcl(settings_data))

    # Add ServiceNow settings if present
    if servicenow_data:
        config.append('')
        config.append('  # ServiceNow third-party settings')
        config.append('  project_servicenow_settings = {')
        
        # Host (required)
        config.append(f'    host                 = "{servicenow_data.get("host", "")}"')

        # Authentication
        config.append(f'    servicenow_user      = "{servicenow_data.get("serviceNowUser", "")}"')
        config.append(f'    servicenow_password  = "{servicenow_data.get("serviceNowPassword", "")}"')
        config.append(f'    client_id            = "{servicenow_data.get("clientId", "")}"')
        config.append(f'    client_secret        = "{servicenow_data.get("clientSecret", "")}"')
        
        # Configuration fields
        config.append(f'    instance_field       = "{servicenow_data.get("instanceField", "")}"')
        config.append(f'    instance_field_regex = "{servicenow_data.get("instanceFieldRegex", "")}"')
        config.append(f'    timestamp_format     = "{servicenow_data.get("timestampFormat", "")}"')
        config.append(f'    sysparm_query        = "{servicenow_data.get("sysparmQuery", "")}"')
        config.append(f'    proxy                = "{servicenow_data.get("proxy", "")}"')

        # Additional fields
        fields_json = json.dumps(servicenow_data.get('additionalFields', []))
        config.append(f'    additional_fields       = {fields_json}')
        config.append(f'    component_name_rule     = "{servicenow_data.get("componentNameRule", "")}"')
        sn_import_flag = str(servicenow_data.get("serviceNowImportFlag", False)).lower()
        config.append(f'    service_now_import_flag = {sn_import_flag}')

        config.append('  }')
    
    # Add log_label_settings
    config.append('')
    if not log_labels:
        config.append('  log_label_settings = []')
    else:
        config.append('  log_label_settings = [')
        for i, label in enumerate(log_labels):
            config.append('      {')
            config.append(f'        label_type       = "{label["label_type"]}",')
            config.append(f'        log_label_string = jsonencode({json.dumps(label["log_label_string"])})')
            if i < len(log_labels) - 1:
                config.append('      },')
            else:
                config.append('      }')
        config.append('    ]')
    
    # Add json_key_settings if present
    if json_key_settings:
        config.append('')
        config.append('  json_key_settings = [')
        for i, key_setting in enumerate(json_key_settings):
            config.append('    {')
            config.append(f'      json_key                = "{key_setting["json_key"]}"')
            config.append(f'      type                   = "{key_setting["type"]}"')
            config.append(f'      summary_setting         = {format_terraform_value(key_setting["summary_setting"])}')
            config.append(f'      metafield_setting       = {format_terraform_value(key_setting["metafield_setting"])}')
            config.append(f'      dampening_field_setting = {format_terraform_value(key_setting["dampening_field_setting"])}')
            if key_setting.get('notification_setting'):
                config.append(f'      notification_setting              = {format_terraform_value(key_setting["notification_setting"])}')
                display_name = key_setting.get('notification_setting_display_name') or ''
                config.append(f'      notification_setting_display_name = "{display_name}"')
            if i < len(json_key_settings) - 1:
                config.append('    },')
            else:
                config.append('    }')
        config.append('  ]')
    
    config.append('}')
    
    return '\n'.join(config)


def _customer_expr(value: str, customer_name: str | None) -> str:
    """HCL expression for a customer name field: var.if_username when it matches
    this system's own account (the common case), otherwise a quoted literal."""
    if customer_name and value == customer_name:
        return "var.if_username"
    return f'"{value}"'


def _format_string_list(lst: list) -> str:
    """Format a Python list of strings as an HCL list literal: ["a", "b"]."""
    if not lst:
        return "[]"
    items = ", ".join(f'"{s}"' for s in lst)
    return f"[{items}]"


def generate_system_settings_config(system_name: str, kb_global_data: dict | None,
                                    kb_incident_data: dict | None,
                                    notifications_data: dict | None,
                                    system_name_expr: str | None = None,
                                    system_down_data: dict | None = None,
                                    insights_report_data: dict | None = None,
                                    instance_down_items: list | None = None,
                                    miscellaneous_data: dict | None = None,
                                    feedback_learning_data: dict | None = None,
                                    depends_on: str | None = None,
                                    customer_name: str | None = None) -> str:
    """Generate an insightfinder_system_settings Terraform resource block.

    Args:
        system_name: Human-readable system name (used as the resource identifier).
        kb_global_data: Dict from sample_kb_global.json (globalknowledgebasesetting API response).
        kb_incident_data: Dict from sample_kb_incident_prediction.json (IncidentPredictionSetting API response).
        notifications_data: Dict from sample_notifications.json (healthviewsetting API response, single system).
        system_name_expr: HCL expression for system_name attribute. Defaults to a quoted literal.
        miscellaneous_data: Dict with longTerm, shouldAutoShare, rootCauseReverseEntryFilterThreshold,
                            enableCompositeTimeline (from sample_miscellaneous.json).
        feedback_learning_data: Dict from the feedback-learning-setting API response (enabled,
                                instanceLevel, minVoteCount, confidenceThreshold, blockExpiryDays).

    Returns:
        Terraform HCL string for the resource block.
    """
    resource_name = re.sub(r'[^a-z0-9_]', '_', system_name.lower())
    sn_value = system_name_expr if system_name_expr is not None else f'"{system_name}"'
    lines = []
    lines.append(f'resource "insightfinder_system_settings" "{resource_name}" {{')
    if depends_on:
        lines.append(f'  depends_on = [{depends_on}]')
        lines.append('')
    lines.append(f'  system_name = {sn_value}')

    # --- knowledgebase_settings block ---
    has_kb = kb_global_data or kb_incident_data
    if has_kb:
        lines.append('')
        lines.append('  knowledgebase_settings = {')

        if kb_global_data:
            # Scalar global KB fields
            kb_field_map = [
                ('enableGlobalKnowledgeBase',      'enable_global_knowledge_base'),
                ('compositeValidThreshold',        'composite_valid_threshold'),
                ('timelineTopK',                   'timeline_top_k'),
                ('enableIgnoreInstancePrediction', 'enable_ignore_instance_prediction'),
                ('predictionSource',               'prediction_source'),
                ('shareSystemType',                'share_system_type'),
                ('actionExecutionTime',            'action_execution_time'),
                ('autoFixValidationWindow',        'auto_fix_validation_window'),
                ('filterSelfToSelf',               'filter_self_to_self'),
                ('ruleSourceType',                 'rule_source_type'),
            ]
            for api_key, tf_key in kb_field_map:
                if api_key in kb_global_data:
                    lines.append(f'    {tf_key} = {format_terraform_value(kb_global_data[api_key])}')

            # Complex array field: satelliteSystemSet stored as JSON string
            sat = kb_global_data.get('satelliteSystemSet')
            if sat is not None:
                lines.append(f'    satellite_system_set = {format_terraform_value(sat)}')

        if kb_incident_data:
            ip_field_map = [
                ('ruleActiveThreshold',           'rule_active_threshold'),
                ('ruleInactiveThreshold',         'rule_inactive_threshold'),
                ('ruleActiveCondition',           'rule_active_condition'),
                ('falsePositiveTolerance',        'false_positive_tolerance'),
                ('kbTrainingLength',              'kb_training_length'),
                ('tolerance',                     'tolerance'),
                ('enableInsensitiveRuleMatching', 'enable_insensitive_rule_matching'),
            ]
            for api_key, tf_key in ip_field_map:
                if api_key in kb_incident_data:
                    lines.append(f'    {tf_key} = {format_terraform_value(kb_incident_data[api_key])}')

        lines.append('  }')

    # --- notifications_settings block ---
    if notifications_data:
        lines.append('')
        lines.append('  notifications_settings = {')

        # Scalar notification fields
        notif_field_map = [
            ('order',                              'order'),
            ('hideFlag',                           'hide_flag'),
            ('aggregationInterval',               'aggregation_interval'),
            ('enableSplunkExport',                 'enable_splunk_export'),
            ('predictionEmail',                    'prediction_email'),
            ('alertHealthScore',                   'alert_health_score'),
            ('alertFrequency',                     'alert_frequency'),
            ('emailDampeningPeriod',               'email_dampening_period'),
            ('alertsEmailDampeningPeriod',         'alerts_email_dampening_period'),
            ('predictionEmailDampeningPeriod',     'prediction_email_dampening_period'),
            ('enableSystemDownEmailAlert',         'enable_system_down_email_alert'),
            ('onlySendWithRCA',                    'only_send_with_rca'),
            ('enableIncidentPredictionEmailAlert', 'enable_incident_prediction_email_alert'),
            ('enableIncidentDetectionEmailAlert',  'enable_incident_detection_email_alert'),
            ('enableAlertsEmail',                  'enable_alerts_email'),
            ('enableHealthEmailAlert',             'enable_health_email_alert'),
            ('alertEmail',                         'alert_email'),
            ('healthAlertEmail',                   'health_alert_email'),
            ('incidentDetectionEmail',             'incident_detection_email'),
            ('enableRootCauseEmailAlert',          'enable_root_cause_email_alert'),
            ('rootCauseEmail',                     'root_cause_email'),
            ('incidentDampeningWindow',            'incident_dampening_window'),
            ('ticketOpenTime',                     'ticket_open_time'),
            ('componentLevelIncidentConsolidation', 'component_level_incident_consolidation'),
            ('componentLevelDampening',             'component_level_dampening'),
            ('maxNotificationDelayTolerance',       'max_notification_delay_tolerance'),
            ('metricCoOccurrenceBufferMs',          'metric_co_occurrence_buffer_ms'),
            ('anomalyScoreNotificationMinDelta',    'anomaly_score_notification_min_delta'),
            ('enableConsolidationForDampenedIncident', 'enable_consolidation_for_dampened_incident'),
        ]
        # anomalyScoreNotificationSensitivity is intentionally NOT emitted here: it's
        # Computed-only (read-only) in the provider schema and cannot be set via config.
        # Always emitted even when the API omits them (empty string default),
        # so a later drop from the API response doesn't silently delete the
        # attribute from state.
        always_include_defaults = {
            'predictionEmail': '',
            'healthAlertEmail': '',
            'incidentDetectionEmail': '',
            'rootCauseEmail': '',
        }
        for api_key, tf_key in notif_field_map:
            if api_key in notifications_data:
                lines.append(f'    {tf_key} = {format_terraform_value(notifications_data[api_key])}')
            elif api_key in always_include_defaults:
                lines.append(f'    {tf_key} = {format_terraform_value(always_include_defaults[api_key])}')

        # enabledConsolidationAlgorithms is a string list
        consolidation_algos = notifications_data.get('enabledConsolidationAlgorithms')
        if consolidation_algos is not None:
            lines.append(f'    enabled_consolidation_algorithms = {_format_string_list(consolidation_algos)}')

        # Component scope lists for component-level consolidation/dampening (empty = every component)
        for api_key, tf_key in [('componentLevelIncidentConsolidationComponents', 'component_level_incident_consolidation_components'),
                                 ('componentLevelDampeningComponents', 'component_level_dampening_components')]:
            val = notifications_data.get(api_key)
            if val is not None:
                lines.append(f'    {tf_key} = {_format_string_list(val)}')

        # emailConfigPerProjectMap — map of project name to per-project email options
        email_cfgs = notifications_data.get('emailConfigPerProjectMap')
        if email_cfgs is not None:
            if not email_cfgs:
                lines.append('    email_config_per_project = {}')
            else:
                lines.append('    email_config_per_project = {')
                for proj in sorted(email_cfgs):
                    cfg = email_cfgs[proj] or {}
                    pname = str(proj).replace('\\', '\\\\').replace('"', '\\"')
                    send_desc = format_terraform_value(bool(cfg.get('sendMetricDescriptionForLogToMetricIncident', False)))
                    lines.append(f'      "{pname}" = {{')
                    lines.append(f'        send_metric_description_for_log_to_metric_incident = {send_desc}')
                    lines.append('      }')
                lines.append('    }')

        # Complex map fields serialized as JSON strings
        # incident_count_threshold is always emitted (empty map default) so a
        # later drop from the API response doesn't silently delete the attribute.
        for api_key, tf_key, default in [('incidentCountThreshold', 'incident_count_threshold', {}),
                                          ('assignmentMap', 'assignment_map', None)]:
            val = notifications_data.get(api_key, default)
            if val is not None:
                lines.append(f'    {tf_key} = {format_terraform_value(val)}')

        # localKbSensitivities (array), notificationDelayConfig (object), and
        # dependencyConsolidationSetting (object) — complex fields serialized as JSON
        # strings, only emitted when present in the API response.
        for api_key, tf_key in [('localKbSensitivities', 'local_kb_sensitivities'),
                                 ('notificationDelayConfig', 'notification_delay_config'),
                                 ('dependencyConsolidationSetting', 'dependency_consolidation_setting')]:
            val = notifications_data.get(api_key)
            if val is not None:
                lines.append(f'    {tf_key} = {format_terraform_value(val)}')

        # system_down_notification — only include if enabled
        if system_down_data and system_down_data.get("enableSystemDownEmailAlert"):
            lines.append('')
            lines.append('    system_down_notification = {')
            lines.append(f'      enable_system_down_email_alert = true')
            lines.append(f'      email_dampening_period         = {system_down_data.get("emailDampeningPeriod", 3600000)}')
            lines.append(f'      email_set                      = {_format_string_list(system_down_data.get("emailSet") or [])}')
            lines.append('    }')

        # daily_report_notification — only include if enabled
        if insights_report_data and insights_report_data.get("enableDailyInsightsReport"):
            lines.append('')
            lines.append('    daily_report_notification = {')
            lines.append(f'      enable_insights_report = true')
            lines.append(f'      email_set              = {_format_string_list(insights_report_data.get("emailSet") or [])}')
            lines.append('    }')

        # weekly_report_notification — only include if enabled
        if insights_report_data and insights_report_data.get("enableWeeklyInsightsReport"):
            lines.append('')
            lines.append('    weekly_report_notification = {')
            lines.append(f'      enable_insights_report = true')
            lines.append(f'      email_set              = {_format_string_list(insights_report_data.get("weeklyEmailSet") or [])}')
            lines.append('    }')

        # instance_down_notification — one block per project where instanceDownEnable=true
        if instance_down_items:
            lines.append('')
            lines.append('    instance_down_notification = [')
            for i, item in enumerate(instance_down_items):
                is_last = i == len(instance_down_items) - 1
                lines.append('      {')
                lines.append(f'        project_name              = "{item["projectName"]}"')
                lines.append(f'        instance_down_enable      = true')
                lines.append(f'        instance_down_dampening   = {item.get("instanceDownDampening", 3600000)}')
                lines.append(f'        instance_down_threshold   = {item.get("instanceDownThreshold", 3600000)}')
                lines.append(f'        instance_down_report_number = {item.get("instanceDownReportNumber", 50)}')
                lines.append(f'        instance_down_emails      = {_format_string_list(item.get("instanceDownEmails") or [])}')
                lines.append('      }' + ('' if is_last else ','))
            lines.append('    ]')

        # project_level_dampening_windows — one block per entry in projectLevelDampeningWindows
        pldw = notifications_data.get('projectLevelDampeningWindows') or []
        if pldw:
            lines.append('')
            lines.append('    project_level_dampening_windows = [')
            for i, entry in enumerate(pldw):
                is_last = i == len(pldw) - 1
                lines.append('      {')
                lines.append(f'        source_project  = "{entry.get("ps", "")}"')
                lines.append(f'        target_project  = "{entry.get("pt", "")}"')
                lines.append(f'        source_customer = {_customer_expr(entry.get("cs", ""), customer_name)}')
                lines.append(f'        target_customer = {_customer_expr(entry.get("ct", ""), customer_name)}')
                lines.append(f'        duration        = {entry.get("d", 0)}')
                if "st" in entry:
                    lines.append(f'        similarity_threshold = {entry.get("st")}')
                lines.append('      }' + ('' if is_last else ','))
            lines.append('    ]')

        # project_level_dampening_periods — one block per entry in projectLevelDampeningPeriods
        pldp = notifications_data.get('projectLevelDampeningPeriods') or []
        if pldp:
            lines.append('')
            lines.append('    project_level_dampening_periods = [')
            for i, entry in enumerate(pldp):
                is_last = i == len(pldp) - 1
                lines.append('      {')
                lines.append(f'        project  = "{entry.get("p", "")}"')
                lines.append(f'        customer = {_customer_expr(entry.get("c", ""), customer_name)}')
                lines.append(f'        duration = {entry.get("d", 0)}')
                lines.append('      }' + ('' if is_last else ','))
            lines.append('    ]')

        # custom_consolidation_rules
        ccr = notifications_data.get('customConsolidationRules') or []
        if not ccr:
            lines.append('    custom_consolidation_rules = []')
        else:
            lines.append('')
            lines.append('    custom_consolidation_rules = [')
            for r_idx, rule in enumerate(ccr):
                r_is_last = r_idx == len(ccr) - 1
                lines.append('      {')

                # pri — run the rule before all other consolidation algorithms
                if 'pri' in rule:
                    lines.append(f'        priority = {format_terraform_value(bool(rule.get("pri")))}')

                # project_entries
                project_entries = rule.get('projectEntries') or []
                if project_entries:
                    lines.append('        project_entries = [')
                    for pe_idx, pe in enumerate(project_entries):
                        pe_is_last = pe_idx == len(project_entries) - 1
                        pname = str(pe.get('projectName', '')).replace('\\', '\\\\').replace('"', '\\"')
                        lines.append('          {')
                        lines.append(f'            project_name = "{pname}"')
                        conditions = pe.get('conditions') or []
                        if conditions:
                            lines.append('            conditions = [')
                            for c_idx, cond in enumerate(conditions):
                                c_is_last = c_idx == len(conditions) - 1
                                ctype = str(cond.get('type', '')).replace('"', '\\"')
                                ckw   = str(cond.get('keyword', '')).replace('\\', '\\\\').replace('"', '\\"')
                                lines.append('              {')
                                lines.append(f'                type    = "{ctype}"')
                                lines.append(f'                keyword = "{ckw}"')
                                lines.append('              }' + ('' if c_is_last else ','))
                            lines.append('            ]')
                        lines.append('          }' + ('' if pe_is_last else ','))
                    lines.append('        ]')

                # field_correlations
                field_correlations = rule.get('fieldCorrelations') or []
                if field_correlations:
                    lines.append('        field_correlations = [')
                    for fc_idx, fc in enumerate(field_correlations):
                        fc_is_last = fc_idx == len(field_correlations) - 1
                        lines.append('          {')
                        pfks = fc.get('projectFieldKeys') or []
                        if pfks:
                            lines.append('            project_field_keys = [')
                            for pk_idx, pk in enumerate(pfks):
                                pk_is_last = pk_idx == len(pfks) - 1
                                pkname = str(pk.get('projectName', '')).replace('\\', '\\\\').replace('"', '\\"')
                                pktype = str(pk.get('type', '')).replace('"', '\\"')
                                lines.append('              {')
                                lines.append(f'                project_name = "{pkname}"')
                                lines.append(f'                type         = "{pktype}"')
                                fk = pk.get('fieldKey')
                                if fk is not None:
                                    fk_escaped = str(fk).replace('\\', '\\\\').replace('"', '\\"')
                                    lines.append(f'                field_key    = "{fk_escaped}"')
                                lines.append('              }' + ('' if pk_is_last else ','))
                            lines.append('            ]')
                        lines.append('          }' + ('' if fc_is_last else ','))
                    lines.append('        ]')

                lines.append('      }' + ('' if r_is_last else ','))
            lines.append('    ]')

        # metric_log_consolidation_configs
        mlcc = notifications_data.get('metricLogConsolidationConfigs') or []
        if not mlcc:
            lines.append('    metric_log_consolidation_configs = []')
        else:
            lines.append('')
            lines.append('    metric_log_consolidation_configs = [')
            for m_idx, cfg in enumerate(mlcc):
                m_is_last = m_idx == len(mlcc) - 1
                mp = str(cfg.get('metricProjectName', '')).replace('\\', '\\\\').replace('"', '\\"')
                lp = str(cfg.get('logProjectName', '')).replace('\\', '\\\\').replace('"', '\\"')
                field_keys = cfg.get('fieldKeys') or []
                lines.append('      {')
                lines.append(f'        metric_project_name = "{mp}"')
                lines.append(f'        log_project_name    = "{lp}"')
                lines.append(f'        field_keys          = {_format_string_list(field_keys)}')
                lines.append('      }' + ('' if m_is_last else ','))
            lines.append('    ]')

        lines.append('  }')

    # --- miscellaneous_settings block ---
    if miscellaneous_data:
        lines.append('')
        lines.append('  miscellaneous_settings = {')
        misc_field_map = [
            ('longTerm',                             'healthview_longterm'),
            ('shouldAutoShare',                      'should_auto_share'),
            ('rootCauseReverseEntryFilterThreshold', 'rootcause_reverse_entry_filter_threshold'),
            ('enableCompositeTimeline',              'enable_composite_timeline'),
        ]
        for api_key, tf_key in misc_field_map:
            if api_key in miscellaneous_data:
                lines.append(f'    {tf_key} = {format_terraform_value(miscellaneous_data[api_key])}')
        lines.append('  }')

    # --- feedback_learning_setting block ---
    if feedback_learning_data:
        lines.append('')
        lines.append('  feedback_learning_setting = {')
        feedback_field_map = [
            ('enabled',             'enabled'),
            ('instanceLevel',       'instance_level'),
            ('minVoteCount',        'min_vote_count'),
            ('confidenceThreshold', 'confidence_threshold'),
            ('blockExpiryDays',     'block_expiry_days'),
        ]
        for api_key, tf_key in feedback_field_map:
            if api_key in feedback_learning_data:
                lines.append(f'    {tf_key} = {format_terraform_value(feedback_learning_data[api_key])}')
        lines.append('  }')

    lines.append('}')
    return '\n'.join(lines)


def main():
    """Main function to generate Terraform configuration from CLI arguments."""
    parser = argparse.ArgumentParser(
        description='Generate Terraform configuration from InsightFinder API raw data',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Project-level only
  python generate_terraform_cli.py --settings sample_settings.json --keywords sample_keywords.json

  # Specify output file
  python generate_terraform_cli.py --settings sample_settings.json --keywords sample_keywords.json \\
      --output myproject.tf

  # With JSON key settings
  python generate_terraform_cli.py --settings sample_settings.json --keywords sample_keywords.json \\
      --json-keys sample_jsonkey.json --summary-metafield sample_summary_and_metafields.json

  # With system-level settings (fetched via fetch_insightfinder_data.py --system-name ...)
  python generate_terraform_cli.py --settings sample_settings.json --keywords sample_keywords.json \\
      --system-name "My System" \\
      --kb-global sample_kb_global.json \\
      --kb-incident-prediction sample_kb_incident_prediction.json \\
      --notifications sample_notifications.json \\
      --miscellaneous sample_miscellaneous.json

  # Full example: project + system settings + ServiceNow
  python generate_terraform_cli.py --settings sample_settings.json --keywords sample_keywords.json \\
      --servicenow servicenow.json \\
      --system-name "My System" \\
      --kb-global sample_kb_global.json \\
      --notifications sample_notifications.json \\
      --output full_config.tf

  # Append to existing Terraform file (no provider block)
  python generate_terraform_cli.py --settings sample_settings.json --keywords sample_keywords.json \\
      --output existing.tf --no-provider
        """
    )
    
    parser.add_argument('--settings', help='Path to settings JSON file (sample_settings.json)')
    parser.add_argument('--keywords', help='Path to keywords JSON file (sample_keywords.json)')
    parser.add_argument('--servicenow-external-settings', dest='servicenow_external_settings',
                        help='Path to external ServiceNow settings JSON '
                             '(extServiceAllInfo API response). Generates insightfinder_servicenow '
                             'resources at environment level (not tied to any system).')
    parser.add_argument('--servicenow', help='Path to ServiceNow settings JSON file (optional)')
    parser.add_argument('--json-keys', help='Path to JSON keys definition file (optional, sample_jsonkey.json)')
    parser.add_argument('--summary-metafield',
                        help='Path to summary and metafield settings JSON file (optional, sample_summary_and_metafields.json)')
    parser.add_argument('--output', '-o', help='Output Terraform file (default: <project_name>.tf)')
    parser.add_argument('--project-name', help='Override project name from settings')
    parser.add_argument('--system-name', default='NBC Stage',
                        help='System display name used in insightfinder_system_settings resource (default: NBC Stage)')
    parser.add_argument('--base-url', default='https://nbc.insightfinder.com',
                        help='InsightFinder base URL (default: https://nbc.insightfinder.com)')
    parser.add_argument('--no-provider', action='store_true',
                        help='Skip provider block (for appending to existing config)')
    # System-level settings files (produced by fetch_insightfinder_data.py --system-name ...)
    parser.add_argument('--kb-global', dest='kb_global',
                        help='Path to global knowledge base settings JSON (sample_kb_global.json)')
    parser.add_argument('--kb-incident-prediction', dest='kb_incident_prediction',
                        help='Path to incident prediction settings JSON (sample_kb_incident_prediction.json)')
    parser.add_argument('--notifications', dest='notifications',
                        help='Path to notifications/health-view settings JSON (sample_notifications.json)')
    parser.add_argument('--miscellaneous', dest='miscellaneous',
                        help='Path to miscellaneous system framework settings JSON (sample_miscellaneous.json)')
    parser.add_argument('--feedback-learning', dest='feedback_learning',
                        help='Path to feedback learning settings JSON (feedback-learning-setting API response)')
    
    args = parser.parse_args()

    # Validate argument combinations
    if not args.settings and not args.servicenow_external_settings:
        parser.error("at least one of --settings or --servicenow-external-settings is required")
    if args.settings and not args.keywords:
        parser.error("--keywords is required when --settings is provided")

    # -----------------------------------------------------------------------
    # ServiceNow-only mode: generate insightfinder_servicenow resources from
    # the external settings API response (environment-level, no system/project).
    # -----------------------------------------------------------------------
    if args.servicenow_external_settings and not args.settings:
        try:
            with open(args.servicenow_external_settings, 'r') as f:
                ext_raw = json.load(f)
        except FileNotFoundError:
            print(f"Error: File not found: {args.servicenow_external_settings}", file=sys.stderr)
            sys.exit(1)
        except json.JSONDecodeError as e:
            print(f"Error: Invalid JSON in external settings file: {e}", file=sys.stderr)
            sys.exit(1)

        entries_raw = ext_raw.get("extServiceAllInfo", [])
        sn_entries = [_parse_servicenow_entry(e) for e in entries_raw]
        sn_entries = [e for e in sn_entries if e is not None]

        if not sn_entries:
            print("Warning: No valid ServiceNow configurations found in the input file.", file=sys.stderr)
            sys.exit(0)

        output_file = args.output or "servicenow.tf"
        sn_hcl = generate_servicenow_env_config(
            sn_entries=sn_entries,
            include_provider=not args.no_provider,
            base_url=args.base_url,
            use_vars=False,  # CLI mode: output placeholders, not var refs
        )

        with open(output_file, 'w') as f:
            f.write(sn_hcl)

        print(f"\nServiceNow Terraform configuration generated: {output_file}")
        print(f"   Configurations: {len(sn_entries)}")
        for e in sn_entries:
            print(f"   - {e['account']} @ {e['service_host']}")
        print("\nNote: Replace TODO placeholders (password, app_key, system_names) before applying.")
        print("Next steps:")
        print("1. Review and update placeholder values in the generated file")
        print("2. Run: terraform init")
        print("3. Run: terraform plan")
        print("4. Run: terraform apply")
        return

    # -----------------------------------------------------------------------
    # Project mode (existing behaviour): load settings and generate project TF
    # -----------------------------------------------------------------------

    # Load settings
    try:
        with open(args.settings, 'r') as f:
            settings_raw = json.load(f)
    except FileNotFoundError:
        print(f"Error: Settings file not found: {args.settings}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON in settings file: {e}", file=sys.stderr)
        sys.exit(1)
    
    # Load keywords
    try:
        with open(args.keywords, 'r') as f:
            keywords_raw = json.load(f)
    except FileNotFoundError:
        print(f"Error: Keywords file not found: {args.keywords}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON in keywords file: {e}", file=sys.stderr)
        sys.exit(1)
    
    # Parse project name and settings from settings file
    project_name = args.project_name
    settings_data = None
    
    if "settingList" in settings_raw:
        for proj_name, settings_str in settings_raw["settingList"].items():
            if not project_name:
                project_name = proj_name
            settings_data = parse_project_settings(settings_str)
            break
    else:
        print("Error: No 'settingList' found in settings data", file=sys.stderr)
        sys.exit(1)
    
    if not project_name:
        print("Error: No project found in settings data", file=sys.stderr)
        sys.exit(1)
    
    keywords_data = keywords_raw.get("keywords", {})
    
    # Load ServiceNow settings if provided
    servicenow_data = None
    if args.servicenow:
        try:
            with open(args.servicenow, 'r') as f:
                servicenow_data = json.load(f)
            print(f"📄 ServiceNow settings loaded from: {args.servicenow}")
        except FileNotFoundError:
            print(f"Warning: ServiceNow file not found: {args.servicenow}", file=sys.stderr)
        except json.JSONDecodeError as e:
            print(f"Warning: Invalid JSON in ServiceNow file: {e}", file=sys.stderr)
    
    # Load JSON keys if provided
    json_keys_data = None
    if args.json_keys:
        try:
            with open(args.json_keys, 'r') as f:
                json_keys_data = json.load(f)
            print(f"📄 JSON keys loaded from: {args.json_keys}")
        except FileNotFoundError:
            print(f"Warning: JSON keys file not found: {args.json_keys}", file=sys.stderr)
        except json.JSONDecodeError as e:
            print(f"Warning: Invalid JSON in JSON keys file: {e}", file=sys.stderr)
    
    # Load summary and metafield settings if provided, otherwise default to empty lists
    summary_settings = []
    metafield_settings = []
    dampening_field_settings = []
    notification_settings = {}
    if args.summary_metafield:
        try:
            with open(args.summary_metafield, 'r') as f:
                summary_meta_data = json.load(f)
                summary_settings = summary_meta_data.get('summarySetting', [])
                metafield_settings = summary_meta_data.get('metaFieldSetting', [])
                dampening_field_settings = summary_meta_data.get('dampeningFieldSetting', [])
                notification_settings = summary_meta_data.get('notificationSetting', {})
            print(f"📄 Summary and metafield settings loaded from: {args.summary_metafield}")
        except FileNotFoundError:
            print(f"Warning: Summary/metafield file not found: {args.summary_metafield}", file=sys.stderr)
        except json.JSONDecodeError as e:
            print(f"Warning: Invalid JSON in summary/metafield file: {e}", file=sys.stderr)
    else:
        print(":information_source:  No summary/metafield file provided - all settings default to false")
    
    # Load system-level settings files (optional)
    kb_global_data = None
    if args.kb_global:
        try:
            with open(args.kb_global, 'r') as f:
                kb_global_data = json.load(f)
            print(f"Loaded global KB settings from: {args.kb_global}")
        except FileNotFoundError:
            print(f"Warning: KB global file not found: {args.kb_global}", file=sys.stderr)
        except json.JSONDecodeError as e:
            print(f"Warning: Invalid JSON in KB global file: {e}", file=sys.stderr)

    kb_incident_data = None
    if args.kb_incident_prediction:
        try:
            with open(args.kb_incident_prediction, 'r') as f:
                kb_incident_data = json.load(f)
            print(f"Loaded incident prediction settings from: {args.kb_incident_prediction}")
        except FileNotFoundError:
            print(f"Warning: KB incident prediction file not found: {args.kb_incident_prediction}", file=sys.stderr)
        except json.JSONDecodeError as e:
            print(f"Warning: Invalid JSON in KB incident prediction file: {e}", file=sys.stderr)

    notifications_data = None
    if args.notifications:
        try:
            with open(args.notifications, 'r') as f:
                notifications_data = json.load(f)
            print(f"Loaded notifications settings from: {args.notifications}")
        except FileNotFoundError:
            print(f"Warning: Notifications file not found: {args.notifications}", file=sys.stderr)
        except json.JSONDecodeError as e:
            print(f"Warning: Invalid JSON in notifications file: {e}", file=sys.stderr)

    miscellaneous_data = None
    if args.miscellaneous:
        try:
            with open(args.miscellaneous, 'r') as f:
                miscellaneous_data = json.load(f)
            print(f"Loaded miscellaneous settings from: {args.miscellaneous}")
        except FileNotFoundError:
            print(f"Warning: Miscellaneous file not found: {args.miscellaneous}", file=sys.stderr)
        except json.JSONDecodeError as e:
            print(f"Warning: Invalid JSON in miscellaneous file: {e}", file=sys.stderr)

    feedback_learning_data = None
    if args.feedback_learning:
        try:
            with open(args.feedback_learning, 'r') as f:
                feedback_learning_data = json.load(f)
            print(f"Loaded feedback learning settings from: {args.feedback_learning}")
        except FileNotFoundError:
            print(f"Warning: Feedback learning file not found: {args.feedback_learning}", file=sys.stderr)
        except json.JSONDecodeError as e:
            print(f"Warning: Invalid JSON in feedback learning file: {e}", file=sys.stderr)

    # Generate Terraform configuration
    terraform_config = generate_terraform_config(
        project_name=project_name,
        settings_data=settings_data,
        keywords_data=keywords_data,
        servicenow_data=servicenow_data,
        json_keys_data=json_keys_data,
        summary_settings=summary_settings,
        metafield_settings=metafield_settings,
        dampening_field_settings=dampening_field_settings,
        notification_settings=notification_settings,
        system_name=args.system_name,
        base_url=args.base_url,
        include_provider=not args.no_provider
    )

    # Append system-level settings block if any system data was provided
    has_system_settings = (kb_global_data or kb_incident_data or notifications_data or miscellaneous_data
                           or feedback_learning_data)
    system_settings_config = ""
    if has_system_settings:
        system_settings_config = "\n\n" + generate_system_settings_config(
            system_name=args.system_name,
            kb_global_data=kb_global_data,
            kb_incident_data=kb_incident_data,
            notifications_data=notifications_data,
            miscellaneous_data=miscellaneous_data,
            feedback_learning_data=feedback_learning_data,
        )

    # Determine output file
    if args.output:
        output_file = args.output
    else:
        output_file = f"{project_name.lower().replace('-', '_')}.tf"

    # Write to file
    with open(output_file, 'w') as f:
        f.write(terraform_config)
        if system_settings_config:
            f.write(system_settings_config)

    print(f"\nTerraform configuration generated: {output_file}")
    print(f"   Project: {project_name}")
    print(f"   System:  {args.system_name}")
    if has_system_settings:
        blocks = []
        if kb_global_data or kb_incident_data:
            blocks.append("knowledgebase_settings")
        if notifications_data:
            blocks.append("notifications_settings")
        if miscellaneous_data:
            blocks.append("miscellaneous_settings")
        if feedback_learning_data:
            blocks.append("feedback_learning_setting")
        print(f"   System settings blocks: {', '.join(blocks)}")

    # Also generate environment-level ServiceNow config if provided alongside project
    if args.servicenow_external_settings:
        try:
            with open(args.servicenow_external_settings, 'r') as f:
                ext_raw = json.load(f)
            entries_raw = ext_raw.get("extServiceAllInfo", [])
            sn_entries = [_parse_servicenow_entry(e) for e in entries_raw]
            sn_entries = [e for e in sn_entries if e is not None]
            if sn_entries:
                sn_output = "servicenow.tf"
                sn_hcl = generate_servicenow_env_config(
                    sn_entries=sn_entries,
                    include_provider=False,  # already emitted by the project file
                    base_url=args.base_url,
                    use_vars=False,
                )
                with open(sn_output, 'w') as f:
                    f.write(sn_hcl)
                print(f"   ServiceNow env config: {sn_output} ({len(sn_entries)} resource(s))")
        except (FileNotFoundError, json.JSONDecodeError, Exception) as e:
            print(f"Warning: Could not generate ServiceNow env config: {e}", file=sys.stderr)

    print("\nNext steps:")
    print("1. Review the generated file")
    print("2. Run: terraform init")
    print("3. Run: terraform plan")
    print("4. Run: terraform apply")


if __name__ == "__main__":
    main()
