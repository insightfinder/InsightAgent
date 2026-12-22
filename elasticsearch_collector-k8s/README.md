# elasticsearch_collector-k8s

Rebuild image to resolve CVEs.

## InsightFinder health check and checkpoint

Before sending, each streaming run calls `<if_url>/api/v3/health`. If InsightFinder is not healthy the run sends
nothing. The end of the last time window that was fully sent is saved per project/system as a key
`<project_name>__<system_name>` in the ConfigMap named by `CHECKPOINT_CONFIGMAP`. When InsightFinder is healthy
again, the next runs query the source again from the checkpoint and send the missed windows before streaming
resumes. The checkpoint only moves after a window is sent, so a failed send is retried on the next run.

Environment variables (set by the Helm chart):

| Variable | Default | |
|---|---|---|
| `CHECKPOINT_CONFIGMAP` | unset | ConfigMap with the checkpoints; checkpointing is off when unset |
| `NAMESPACE` | `default` | Namespace of the ConfigMap |
| `CHECKPOINT_MAX_BACKFILL` | `86400` | Max seconds to backfill after an outage; older data is skipped |
| `CHECKPOINT_MAX_WINDOWS` | `12` | Max windows sent in one run while catching up |
| `IF_HEALTH_CHECK` | `true` | Set to `false` to skip the health check |

Replay (`his_time_range`) and testing (`-t`) runs ignore the health check and checkpoint.

```bash
# view checkpoints (epoch seconds)
kubectl -n <namespace> get configmap <release>-checkpoint -o yaml
# resend from a given time for one project
kubectl -n <namespace> patch configmap <release>-checkpoint --type merge -p '{"data":{"<project>__<system>":"<epoch>"}}'
```
