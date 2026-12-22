"""
InsightFinder health check and send checkpoints for the k8s agents.

The checkpoint is the end timestamp (epoch seconds) of the last time window whose data
was fully sent to InsightFinder. It is stored in a ConfigMap with one key per
project/system, so it survives pod restarts and leader changes. When InsightFinder is
not healthy, or a send fails, the checkpoint is not moved; on a later run the agent
re-queries the source from the checkpoint and catches up before streaming again.

Settings come from environment variables set by the Helm chart:
  CHECKPOINT_CONFIGMAP     ConfigMap holding the checkpoints; checkpointing is off when unset
  NAMESPACE                namespace of the ConfigMap
  CHECKPOINT_MAX_BACKFILL  max seconds to backfill after an outage, default 86400
  CHECKPOINT_MAX_WINDOWS   max windows to send in one run while catching up, default 12
  IF_HEALTH_CHECK          set to false to skip the health check, default true
"""
import hashlib
import math
import os
import re
import urllib.parse

import requests

HEALTH_API = 'api/v3/health'
HEALTH_TIMEOUT_SECONDS = 10
DEFAULT_MAX_BACKFILL_SECONDS = 86400
DEFAULT_MAX_WINDOWS = 12
KEY_MAX_LENGTH = 200
KEY_INVALID_CHARS = re.compile(r'[^-._a-zA-Z0-9]')


class CheckpointUnavailable(Exception):
    pass


def env_int(name, default):
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def health_check_enabled():
    return os.getenv('IF_HEALTH_CHECK', 'true').strip().lower() not in ('false', 'no', '0')


def is_if_healthy(logger, if_url, proxies=None):
    """ returns True if the InsightFinder health API reports success """
    if not health_check_enabled():
        return True

    url = urllib.parse.urljoin(if_url, HEALTH_API)
    try:
        response = requests.get(url, proxies=proxies, verify=False, timeout=HEALTH_TIMEOUT_SECONDS)
        if response.status_code == 200 and response.json().get('success') is True:
            return True
        logger.warning('InsightFinder is not healthy. {} returned {}: {}'.format(
            url, response.status_code, response.text[:200]))
    except Exception as e:
        logger.warning('InsightFinder health check failed. {}: {}'.format(url, e))
    return False


def checkpoint_key(project_name, system_name):
    """ ConfigMap key for a project/system; keys may only contain [-._a-zA-Z0-9] """
    raw = '{}__{}'.format(project_name or '', system_name or '')
    key = KEY_INVALID_CHARS.sub('_', raw)
    if key != raw or len(key) > KEY_MAX_LENGTH:
        # keep keys unique when characters were replaced or the key was cut
        key = '{}-{}'.format(key[:KEY_MAX_LENGTH], hashlib.sha1(raw.encode()).hexdigest()[:8])
    return key


def plan_windows(logger, last_end, target_end, window, run_interval):
    """
    returns the [start, end) windows to query and send this run, oldest first.
    last_end is the checkpoint (None if there is none), target_end is the end of the newest
    window and should be aligned to the sampling interval.
    """
    if last_end is not None and last_end > target_end:
        logger.warning('Checkpoint {} is ahead of the current time {}, ignoring it'.format(last_end, target_end))
        last_end = None

    # no checkpoint: only the latest window, as without checkpointing
    if last_end is None:
        return [(target_end - window, target_end)]

    max_backfill = env_int('CHECKPOINT_MAX_BACKFILL', DEFAULT_MAX_BACKFILL_SECONDS)
    oldest_start = target_end - max_backfill
    if last_end < oldest_start:
        logger.warning('Checkpoint {} is older than the max backfill of {}s, data from {} to {} is skipped'.format(
            last_end, max_backfill, last_end, oldest_start))
        last_end = oldest_start

    # always allow enough windows to keep up with the run interval
    max_windows = max(env_int('CHECKPOINT_MAX_WINDOWS', DEFAULT_MAX_WINDOWS),
                      math.ceil(run_interval / window) + 1)

    windows = []
    start = last_end
    while start < target_end and len(windows) < max_windows:
        end = min(start + window, target_end)
        windows.append((start, end))
        start = end

    if len(windows) > 1:
        logger.info('Catching up from checkpoint {}: {} windows this run, {}s behind'.format(
            last_end, len(windows), target_end - last_end))
    return windows


class CheckpointStore:
    """ send checkpoints stored in a ConfigMap, one key per project/system """

    def __init__(self, logger, name, namespace):
        from kubernetes import client, config
        try:
            config.load_incluster_config()
        except config.ConfigException:
            config.load_kube_config()

        self.logger = logger
        self.name = name
        self.namespace = namespace
        self.client = client
        self.api = client.CoreV1Api()

    @classmethod
    def from_env(cls, logger):
        """ returns the store configured by the environment, or None if checkpointing is off """
        name = os.getenv('CHECKPOINT_CONFIGMAP', '').strip()
        if not name:
            return None
        try:
            return cls(logger, name, os.getenv('NAMESPACE', 'default'))
        except Exception as e:
            logger.error('Checkpointing is disabled, failed to load Kubernetes config: {}'.format(e))
            return None

    def get(self, key):
        """ returns the checkpoint for key, None if there is none; raises CheckpointUnavailable """
        from kubernetes.client.rest import ApiException
        try:
            config_map = self.api.read_namespaced_config_map(self.name, self.namespace)
        except ApiException as e:
            if e.status == 404:
                return None
            raise CheckpointUnavailable('read ConfigMap {}: {} {}'.format(self.name, e.status, e.reason))
        except Exception as e:
            raise CheckpointUnavailable('read ConfigMap {}: {}'.format(self.name, e))

        value = (config_map.data or {}).get(key)
        if not value:
            return None
        try:
            return int(value)
        except ValueError:
            self.logger.warning('Ignoring invalid checkpoint {}={}'.format(key, value))
            return None

    def set(self, key, timestamp):
        """ saves the checkpoint for key, creating the ConfigMap if needed; returns True on success """
        from kubernetes.client.rest import ApiException
        data = {key: str(int(timestamp))}
        try:
            # only this key is changed, other configs may update their keys at the same time
            self.api.patch_namespaced_config_map(self.name, self.namespace, {'data': data})
            return True
        except ApiException as e:
            if e.status != 404:
                self.logger.error('Failed to save checkpoint {}: {} {}'.format(key, e.status, e.reason))
                return False
        except Exception as e:
            self.logger.error('Failed to save checkpoint {}: {}'.format(key, e))
            return False

        try:
            body = self.client.V1ConfigMap(metadata=self.client.V1ObjectMeta(name=self.name), data=data)
            self.api.create_namespaced_config_map(self.namespace, body)
            self.logger.info('Created checkpoint ConfigMap {}'.format(self.name))
            return True
        except ApiException as e:
            if e.status == 409:
                # created by another config in the meantime
                return self.set(key, timestamp)
            self.logger.error('Failed to save checkpoint {}: {} {}'.format(key, e.status, e.reason))
        except Exception as e:
            self.logger.error('Failed to save checkpoint {}: {}'.format(key, e))
        return False


def align_down(timestamp, interval):
    """ floors an epoch-seconds timestamp to the interval """
    return timestamp - timestamp % interval if interval > 0 else timestamp
