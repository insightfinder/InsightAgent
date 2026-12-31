# Copilot Studio Agent

Finds agents built in Microsoft Copilot Studio and sends their traces to InsightFinder.

Every minute it:

1. Reads the agent list from Dataverse and passes new or changed agents to AI WatchTower (AW).
2. Finds traces that got new spans in Application Insights since the last check.
3. Waits until a trace is complete and AW has the agent ready.
4. Converts the trace to OTLP and sends it to TraceServer over gRPC.

It only makes outgoing calls. Run one instance per Power Platform environment. Two instances would send every trace twice.

## Requirements

- Python 3.12
- The environment's Copilot Studio data export to Application Insights is on
- An Entra app with a client secret, read access to the Dataverse `bot` table, and Monitoring Reader on the Application Insights resource
- An InsightFinder user name and license key

## Run

Copy `config.example.yaml` to `config.yaml` and fill it in. Keep secrets in environment variables:

| Variable | Value |
|---|---|
| `COPILOT_CLIENT_SECRET` | Client secret of the Entra app |
| `IF_LICENSE_KEY` | InsightFinder license key, not needed for a dry run |
| `COPILOT_STUDIO_AGENT_CONFIG` | Path of the config file, optional |

```bash
pip install -r requirements.txt
python -m copilot_studio_agent --config config.yaml --once
```

Leave out `--once` to keep it running.

`dryRun: true` is the default. It prints the agents and the converted traces, sends nothing and saves nothing. The output contains the users' questions and the answers.

## What is sent

One trace per question, with the original trace ID, span IDs and times.

| Attribute | Source |
|---|---|
| `service.name` (resource) | Agent name |
| `chat.prompt`, `chat.response` | Question and answer, on the main span only |
| `x-session-id` | `gen_ai.conversation.id` of the main span |
| `chat.username` | `user.id` |
| `iftracer.span.kind` | `agent` or `tool` |
| `agent.display_name` | `gen_ai.agent.name` |
| `tool.name`, `tool.args`, `tool.result`, `tool.is_error` | Tool call spans |
| `gen_ai.request.model` | Same name |
| `chat.prompt_tokens`, `chat.completion_tokens` | Estimated tokens of the whole trace, on the main span only |
| `prompt_tokens`, `response_tokens` | Estimated tokens of one called agent, on its own span, already part of the main span's count |
| `tokens.estimated` | `true` on every span with a token count |
| `error` | `true` when the span failed |

- User names, emails and IP address attributes are not sent. Questions, answers and tool results are sent as they are.
- When one agent calls another, the whole trace goes to the agent that got the user's question.
- Greetings are skipped. Agents created inside a workflow are skipped unless `collector.workflows` is on.

## Token counts

Microsoft does not export token counts, so the collector counts the text in the trace with `tiktoken` (`o200k_base`). Nothing is sent to another service for this.

- Input: the question and the results of the tools and agents that were called.
- Output: the answer and the arguments of those calls.
- Every text is counted once.

A web search has no span in the trace. Its text is only in the chat transcript (Dataverse table `conversationtranscript`), which Microsoft writes about 30 minutes after the last message. Set `collector.transcriptWaitSeconds` to count it, 3600 is a good value:

- A trace is held until the transcripts of all its agents are there. After the wait it is sent without them.
- In a chat that goes on for longer than the wait, the first questions are sent without the search tokens.
- Agents created inside a workflow have no transcript. They do not wait, and their searches are not counted.
- Only the counts are sent, not the search results.
- The Entra app needs Read on `conversationtranscript`.

With `0`, the default, traces are sent at once and searches are not counted.

These are estimates and are lower than the real usage. The system prompt, earlier turns of the chat and the model's reasoning are not counted, and a model reads the same text again after each tool call. `o200k_base` is an OpenAI encoding, other vendors count differently. Do not use the counts for billing.

## Workflows

Copilot Studio gives every agent in a workflow its own trace ID, and the traces do not name the workflow. With `collector.workflows: true` the collector joins them:

1. It reads the workflows that contain an agent node and passes them to AW like agents, with the workflow ID as `agentId`.
2. It reads the run history. Each agent node there has a conversation ID, which is also in the trace of that agent. Times are never used to match.
3. When the run has ended and all its agent traces have arrived, it sends them as one trace.

| Part | Value |
|---|---|
| Trace ID | Made from the workflow ID and the run ID, the same on every retry |
| First span | The workflow, with the start, end and status of the run |
| Agent spans | Below the workflow span, with their own span IDs, times, questions and answers |
| Span name of an agent node | Agent name, or the node name when the agent was created inside the workflow |
| `x-session-id` | Run ID |
| `microsoft.trace_id` | The original trace ID in Application Insights |

- An existing agent that is called by a workflow is sent only with the workflow, not again under its own name.
- When a trace is still missing 15 minutes after the end of the run (`rootWaitSeconds`), the rest is sent. A late trace is added to the same trace ID.
- Only runs that started up to one day before the agent trace are searched.
- Agent nodes inside a loop are not matched.

The Entra app needs two more permissions:

| Permission | Without it |
|---|---|
| Read on the Dataverse `workflow` table (shown as Process) | No workflow is found, and agent traces that may belong to one are held |
| Write on the same table, organization level. Microsoft gives the run history only to accounts that can edit the workflow | A warning is logged. Existing agents are sent under their own name, agents created inside a workflow are held for up to 7 days |

The collector only reads. A service principal cannot be added as a co-owner of a workflow, so the rights must come from its Dataverse security role, and they cover every workflow in the environment.

## How duplicates are avoided

- The last check is saved as an arrival time. Each check reads two minutes further back.
- Span IDs are saved after a successful send and kept for one day.
- A trace is sent when it has its first span and nothing new arrived for one minute. Without its first span it is sent after 15 minutes.
- Traces of an agent that is not ready are kept by ID and read again later, for up to 7 days.

The state is one SQLite file (`collector.stateFile`), so it must be on a persistent disk. The container runs as user 10001, which needs write access to it.

## Fixed targets

`insightfinder.staticTargets` sends the traces of an agent straight to a given project and system, without the AW agent API. Use it to test with an agent created by hand in AW.

## Deploy

The Helm chart is `copilot-studio-agent` in the `insightfinder/charts` repo. It runs one replica, keeps the state on a persistent volume, and reads both secrets from an existing Kubernetes Secret with the keys `clientSecret` and `licenseKey`.

Create the Secret before the release, otherwise the pod cannot start.

## Good to know

- TraceServer answers OK even when it later rejects the license key or the project. Check the result in InsightFinder.
- After a restart the agent continues from the saved state. `collector.startTime` is only used when there is no saved state.

## Test

```bash
pip install -r requirements-dev.txt
python -m pytest
```
