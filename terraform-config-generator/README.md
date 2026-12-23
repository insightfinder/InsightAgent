# Terraform Configuration Generator

Scripts that turn live InsightFinder settings into Terraform (HCL), and keep an existing
Terraform repo in step with changes made in the InsightFinder UI.

**Most common task:** someone changed settings in the UI and the Terraform files need to
catch up. Use `sync_environments.py` with the narrowest scope that covers the change:

```bash
# Settings of projects already in Terraform (does not add new projects)
python3 sync_environments.py sync-<alias> --current-only

# System-level settings only (notifications, knowledge base, ...): the fastest option
python3 sync_environments.py sync-<alias> --system-settings-only

# One or more specific projects
python3 sync_environments.py sync-<alias> --project my-project --project my-other-project
```

## Contents

- [Scripts](#scripts)
- [Setup](#setup)
- [Syncing an existing folder](#syncing-an-existing-folder-sync_environmentspy)
  - [Which command should I use?](#which-command-should-i-use)
  - [Recommended workflow](#recommended-workflow)
  - [`--current-only`](#--current-only)
  - [`--system-settings-only`](#--system-settings-only)
  - [`--project`](#--project-name)
  - [Full sync](#full-sync-no-scope-flag)
  - [All options](#all-options)
  - [`sync-all`](#sync-all), [ServiceNow and Slack](#servicenow-and-slack-aliases), [`copy`](#copy), [`fetch-l2m-ids`](#fetch-l2m-ids-alias)
  - [What a sync changes](#what-a-sync-changes)
- [Generating from scratch](#generating-from-scratch-auto_generate_terraformpy)
- [Generating one project by hand](#generating-one-project-by-hand)
- [Other scripts](#other-scripts)
- [Troubleshooting](#troubleshooting)
- [Handling credentials](#handling-credentials)

## Scripts

| Script | Purpose | Changes |
|--------|---------|---------|
| `sync_environments.py` | Refresh a Terraform folder that **already exists** from live settings | Local `.tf` files |
| `auto_generate_terraform.py` | Generate a **new** directory tree for whole environments | Local files under `TerraformFiles/` |
| `fetch_insightfinder_data.py` | Save one project's raw API data as JSON | Local JSON files |
| `generate_terraform_cli.py` | Build one `.tf` file from that JSON | One local `.tf` file |
| `fetch_project_id.py` | Look up a project's `projectKey` and `Global_` component ID | Nothing |
| `check_project_sync.py` | Compare projects across stage/UAT/prod, apply templates, scaffold missing projects | Local `.tf` files |
| `sync_stage_test_infra.py` | Merge missing `json_key_settings` between two stage folders | Local `.tf` files |
| `sort_json_keys.py` | Sort `json_key_settings` in `TerraformFiles/` | Local `.tf` files |
| `poll_new_l2m_projects.py` | Find new log projects, create their L2M projects, open a PR | **Live InsightFinder and GitHub** |
| `setup_l2m_settings.py` | Set log-to-metric settings on projects | **Live InsightFinder** |

L2M means "log to metric": a metric project derived from a log project, named `<project>-L2M`.

## Setup

### 1. Put the scripts inside the Terraform repo

The scripts treat **the parent of their own folder** as the Terraform repo root, and resolve
every `output_dir` against it. Copy this folder to the top level of the Terraform repo:

```bash
cp -r InsightAgent/terraform-config-generator <terraform-repo>/generator-scripts
cd <terraform-repo>/generator-scripts
```

```
<terraform-repo>/
├── NBC/                      # Terraform folders that get updated
└── generator-scripts/        # this folder
    ├── sync_environments.py
    └── sync_targets.yaml     # you create this in step 3
```

Do not symlink it: symlinks are resolved to the real location, giving the wrong repo root.
Keep `generator-scripts/` in the Terraform repo's `.gitignore`.

`auto_generate_terraform.py`, `fetch_insightfinder_data.py`, `generate_terraform_cli.py` and
`fetch_project_id.py` do not depend on the repo root and can run from anywhere.

### 2. Install dependencies

Python 3.10+ and:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install requests pyyaml python-hcl2
```

- `python-hcl2` is optional but recommended. Without it, a sync also rewrites files where only
  the order of keys or set entries differs, which makes noisy diffs.
- The `terraform` CLI should be on your `PATH`, so generated files are run through `terraform fmt`.

### 3. Create `sync_targets.yaml`

```bash
cp sync_targets.example.yaml sync_targets.yaml
```

Fill in the values. This file holds real license keys and is gitignored; **never commit it**.
To keep it elsewhere, pass `--targets /path/to/file.yaml`.

`systems` entries (one Terraform folder for one InsightFinder system):

| Field | Required | Meaning |
|-------|----------|---------|
| `output_dir` | Yes | Folder to update, relative to the Terraform repo root |
| `base_url` | Yes | InsightFinder host that owns the system |
| `username`, `licensekey` | Yes | Credentials of the user that **owns** the system |
| `system_name` | Yes | Exact system display name |
| `project_types` | No | Any of `log`, `metric`, `alert`, `trace`, `deployment`, `incident`. Omit for all |
| `only_include_escalated_ignored` | No | Default `true`: only emit metrics with an escalated-incident or ignored-component rule. `false`: emit every metric |
| `disable_metric_collection` | No | Default `false`. `true`: do not fetch `metric_configurations`, so regenerated files do not contain them |
| `only_include_metrics` | No | Only emit metrics with these names |
| `delay` | No | Seconds to wait between projects. Default `0` |

`servicenow` and `slack` entries have `output_dir`, `file`, `block`, `system_name`, and one or
more named `hosts` with credentials; `default_host` is used unless you pass `--host`.
`copy_pairs` name two `systems` aliases to mirror. See
[`sync_targets.example.yaml`](sync_targets.example.yaml).

### 4. Check it

```bash
python3 sync_environments.py list
```

This prints every alias and its folder, and makes no API calls. `(output_dir MISSING)` means the
path is wrong or the scripts are not directly under the Terraform repo root.

## Syncing an existing folder (`sync_environments.py`)

The command is `sync-` followed by an alias from `list`. For the alias `nbcuat-stageinfra`:

```bash
python3 sync_environments.py sync-nbcuat-stageinfra --current-only
```

### Which command should I use?

**Prefer a scoped sync over a full one.** It gives a smaller diff to review and cannot pull in
projects nobody meant to manage in Terraform.

| What changed in the UI | Use |
|------------------------|-----|
| Notifications, knowledge base, incident prediction or other system settings | `sync-<alias> --system-settings-only` |
| One or a few known projects | `sync-<alias> --project <name>` (repeatable) |
| Several existing projects, or you are not sure which | `sync-<alias> --current-only` |
| A new project should be **added** to Terraform | `sync-<alias>` (full sync) |
| ServiceNow or Slack routing | `sync-<servicenow or slack alias> --current-only`; drop the flag to add new project entries |

What each scope updates in a `systems` folder:

| | Full sync | `--current-only` | `--system-settings-only` | `--project X` |
|---|---|---|---|---|
| Existing project files | Yes | Yes | No | Only X |
| New project files | **Added** | No | No | X, if it has no file yet |
| `system_settings.tf` | Yes | Yes, if it exists | **Yes** | No |
| Wrappers (`log_projects.tf`, ...) | Yes | No | No | No |
| Reports stale files | Yes | Yes | No | No |
| API cost | All projects | All projects | One light call per project, plus system settings | Only X, plus system settings |

`--current-only` limits what is *written*, not what is *fetched*, so it takes about as long as a
full sync. When speed matters, use one of the other two scopes.

### Recommended workflow

```bash
# 1. Start from a clean, up-to-date branch of the Terraform repo
git checkout main && git pull && git checkout -b sync-uat-settings

# 2. Preview. This calls the API but writes nothing
cd generator-scripts
python3 sync_environments.py sync-nbcuat-stageinfra --current-only --dry-run

# 3. Run it
python3 sync_environments.py sync-nbcuat-stageinfra --current-only

# 4. Review every change
cd .. && git status && git diff

# 5. Validate the folder, then plan through your normal process
cd "NBC/NBC UAT/Stage Infra" && terraform init && terraform validate && terraform plan
```

`--dry-run` prints how many files would change and lists stale ones, but not the names of changed
files or their contents. `git diff` after the real run is the actual review, which is why you
should start clean: `git restore <folder>` then undoes changes to tracked files.

The plan should be close to empty, because the files now describe what is already live. Look into
any unexpected change before applying.

### `--current-only`

```bash
python3 sync_environments.py sync-nbcuat-stageinfra --current-only
```

Updates project files that already exist, plus `system_settings.tf` if it exists. Projects that are
live but have no file are skipped, and the `*_projects.tf` wrappers are left alone.

On ServiceNow and Slack aliases it updates existing project entries without adding new ones.
Entries that no longer exist upstream are still removed.

This is the safest default for routine syncs. It can be combined with either flag below.

### `--system-settings-only`

```bash
python3 sync_environments.py sync-nbcuat-stageinfra --system-settings-only
```

Regenerates only `system_settings.tf`. It skips the full per-project fetch and reads just each
project's instance-down setting, which `instance_down_notification` needs.

- Works with `sync-<alias>`, `sync-all` and `copy`, for `systems` aliases only.
- Cannot be combined with `--project`.
- Add `--current-only` to avoid creating the file where there is none.

### `--project NAME`

```bash
# One project
python3 sync_environments.py sync-nbcuat-stageinfra --project adobe-uat

# Several: repeat the flag
python3 sync_environments.py sync-nbcuat-stageinfra --project adobe-uat --project akamai-uat

# A log project and its L2M metric project are separate projects: name both
python3 sync_environments.py sync-nbcuat-stageinfra --project adobe-uat --project adobe-uat-L2M

# Only if it already has a file
python3 sync_environments.py sync-nbcuat-stageinfra --project adobe-uat --current-only
```

- Use the exact, case-sensitive InsightFinder project name (`adobe-uat`), not the file name
  (`adobe_uat.tf`). Quote names containing spaces.
- An unknown name stops the run before anything is written.
- The project's type must be in the alias's `project_types`; otherwise the run reports
  `No matching projects` and writes nothing.
- `system_settings.tf`, wrappers and other projects' settings are not regenerated, and nothing is
  reported stale or pruned.
- If the module wrapper is missing (say, the folder's first trace project), the file is written
  with a warning that it is not wired in. Run a full sync to add the wrapper.
- Works with `sync-<alias>` and `copy`, not `sync-all`, ServiceNow or Slack.

### Full sync (no scope flag)

```bash
python3 sync_environments.py sync-nbcuat-stageinfra
```

Updates everything and **adds a file for every live project** of the configured types. Use it when
you want to bring new projects into Terraform.

Projects with a file but no live counterpart are listed as `[STALE]` and kept.
`--prune` deletes them:

```bash
python3 sync_environments.py sync-nbcuat-stageinfra --dry-run   # check the [STALE] list first
python3 sync_environments.py sync-nbcuat-stageinfra --prune
```

> **Be careful with `--prune`.** "Stale" means "not generated in this run". That includes projects
> whose API fetch failed and projects excluded by `project_types`, not only deleted ones. Deleting a
> file makes Terraform plan to destroy that project. `--prune` also deletes with `--current-only`.
> Check that the run had no errors, and review the deletions in `git diff`.

### All options

| Option | Applies to | Effect |
|--------|-----------|--------|
| `--current-only` | `sync-<alias>`, `sync-all`, `copy` | Only update what already exists |
| `--system-settings-only` | `sync-<systems alias>`, `sync-all`, `copy` | Only `system_settings.tf` |
| `--project NAME` | `sync-<systems alias>`, `copy` | Only this project; repeatable |
| `--dry-run` | All | Write nothing. Syncs still call the API, so credentials are required |
| `--prune` | `sync-<systems alias>`, `sync-all`, `copy` | Delete stale generated files |
| `--host NAME` | `sync-<servicenow or slack alias>` | Use another entry from `hosts` |
| `--targets PATH` | All | Use another registry file |
| `--no-ssl-verify` | All API commands | Skip TLS verification (self-signed certificates only) |

### `sync-all`

```bash
python3 sync_environments.py sync-all --current-only
python3 sync_environments.py sync-all --system-settings-only   # `systems` aliases only
```

Runs every registered alias. One failure does not stop the rest: a summary marks each alias `OK` or
`FAIL`, and the exit code is non-zero if any failed. This touches every environment, so prefer a
single alias when you can.

### ServiceNow and Slack aliases

```bash
python3 sync_environments.py sync-servicenow-nbcuat-system --current-only
python3 sync_environments.py sync-servicenow-nbcuat-system --host stg --current-only
```

These edit individual fields inside one block of an existing file rather than regenerating it.
Passwords, `app_id`, `app_key` and fields the API does not return are left alone. The system must
match exactly one integration on the host; none or several is an error.

Slack webhook URLs are written directly into the `.tf` file. Treat that file as sensitive.

### `copy`

```bash
python3 sync_environments.py copy nbcuat-prod-to-stage --dry-run
python3 sync_environments.py copy nbcuat-prod-to-stage --current-only
python3 sync_environments.py copy nbcuat-prod-to-stage --project adobe-uat
```

Mirrors generated files between the two folders of a `copy_pairs` entry, without API calls. The
scope flags work as above. If the two aliases have different usernames, customer names in
`system_settings.tf` are rewritten to the destination's.

Folders that look like duplicates can belong to different live hosts, so copy only when they are
meant to match. L2M component IDs differ per host: after copying L2M projects, run
`fetch-l2m-ids-<destination alias>`.

### `fetch-l2m-ids-<alias>`

```bash
python3 sync_environments.py fetch-l2m-ids-nbcuat-stageinfra --dry-run
python3 sync_environments.py fetch-l2m-ids-nbcuat-stageinfra
```

Refreshes `l2m-component-ids.auto.tfvars`, which holds each L2M project's `Global_` component ID.
Never copy that file between environments.

If `NBC/BIC-Templates/l2m_project_template.tf` exists in the Terraform repo, this also adds
`metric_configurations` and variable wiring to L2M projects that lack them and are now live. The
optional `metric_config_l2m.json` beside it can exclude projects or override alert settings.

### What a sync changes

For a `systems` alias, within the scope you chose:

- **Regenerated:** `system_settings.tf`, the `*_projects.tf` wrappers, and `.tf` files inside
  `log-projects/`, `metric-projects/`, `l2m-projects/`, `trace-projects/`,
  `change-events-projects/` and `incident-projects/`. Hand edits there are overwritten.
- **L2M wiring:** after any sync except `--system-settings-only`, literal component IDs in
  `l2m-projects/` are replaced with variables, and the matching variable files, `l2m_projects.tf`
  and `l2m-component-ids.auto.tfvars` are updated. This covers the whole folder, so a `--project`
  run can also touch these if their wiring was incomplete.
- **Never touched:** the folder's own `versions.tf`, `provider.tf`, `variables.tf`,
  `terraform.tfvars`, `secret_mapping.json` and `CHANGELOG.md`. These hold backend state keys and
  credential placeholders.

Nothing is ever sent to InsightFinder: a sync only reads from the API.

## Generating from scratch (`auto_generate_terraform.py`)

Use this for a **new** environment. For a folder that already exists, use `sync_environments.py`,
which preserves backend keys and hand-tuned files.

### 1. Configure

Keep real keys out of the tracked `config.yaml` by working on a gitignored copy:

```bash
cp config.yaml config.local.yaml
```

```yaml
Delay: 2      # seconds between projects and between HTTP retries (default 0)
Retries: 3    # attempts per request (default 3)

STAGING:      # environment name; becomes the output folder
  base_url: https://stg.insightfinder.com/
  username: YOUR_USERNAME
  licensekey: YOUR_LICENSE_KEY
  project_types: [log, metric]
  terraform_version: 1.10.1                # provider version for versions.tf (default ">= 1.6.1")
  only_include_escalated_ignored: true     # these three work as in sync_targets.yaml
  disable_metric_collection: false
  only_include_metrics: ["Alert Volume"]
  only_process:                            # omit to process everything the user owns
    systems: ["System A"]                  # every project in these systems
    projects: ["Project C"]                # plus these, wherever they live
```

`terraform_version` is the version of the **InsightFinder provider**, not of Terraform itself.

### 2. Run

```bash
# Preview, listing each file
python3 auto_generate_terraform.py --config config.local.yaml --env STAGING --dry-run

# One environment
python3 auto_generate_terraform.py --config config.local.yaml --env STAGING

# Every environment in the file, to a custom folder
python3 auto_generate_terraform.py --config config.local.yaml --output-dir /path/to/output
```

| Option | Default | Effect |
|--------|---------|--------|
| `--config`, `-c` | `config.yaml` | Config file |
| `--output-dir`, `-o` | `TerraformFiles` | Output root. Existing files are overwritten |
| `--env` | All | One environment, case-insensitive |
| `--dry-run` | Off | List files without writing them |
| `--no-ssl-verify` | Off | Skip TLS verification |

### Output

```
TerraformFiles/
└── STAGING/
    ├── servicenow/               # if the environment has ServiceNow integrations
    ├── slack/                    # if it has Slack integrations
    └── My System/
        ├── versions.tf           # provider version and S3 backend
        ├── provider.tf
        ├── variables.tf
        ├── terraform.tfvars
        ├── system_settings.tf
        ├── log_projects.tf       # one wrapper per project type present
        ├── log-projects/
        │   ├── versions.tf
        │   ├── variables.tf
        │   └── my_project.tf
        ├── l2m_projects.tf
        └── l2m-projects/
```

Before using it, check the backend `bucket`, `key` and `dynamodb_table` in `versions.tf`: they are
filled with InsightFinder defaults. Projects without meaningful settings and `LogFrequency`
(frequency detection) projects are not generated.

To manage the new folder with `sync_environments.py`, move it into the Terraform repo and add a
`systems` entry.

## Generating one project by hand

If the project's folder is already registered, `sync-<alias> --project <name>` is simpler.

```bash
# 1. Fetch. Writes sample_*.json files; add --data-type metric for metric projects
python3 fetch_insightfinder_data.py \
  --host https://app.insightfinder.com \
  --username YOUR_USERNAME --api-key YOUR_LICENSE_KEY --customer-name YOUR_USERNAME \
  --project-name "my-project" --system-name "My System"

# 2. Generate
python3 generate_terraform_cli.py \
  --settings sample_settings.json \
  --keywords sample_keywords.json \
  --json-keys sample_jsonkey.json \
  --summary-metafield sample_summary_and_metafields.json \
  --system-name "My System" \
  --base-url https://app.insightfinder.com \
  --output my_project.tf
```

Always pass `--host`, `--system-name` and `--base-url`; their defaults point at specific
environments. Optional inputs for step 2:

| Option | File |
|--------|------|
| `--servicenow` | `sample_servicenow.json` |
| `--kb-global` | `sample_kb_global.json` |
| `--kb-incident-prediction` | `sample_kb_incident_prediction.json` |
| `--notifications` | `sample_notifications.json` |
| `--miscellaneous` | `sample_miscellaneous.json` |
| `--no-provider` | None; omits the provider block |

With `--servicenow`, the output can contain a plaintext password and client secret. Move them to
variables before committing.

## Other scripts

### `fetch_project_id.py`

```bash
python3 fetch_project_id.py --url https://app.insightfinder.com \
  --username YOUR_USERNAME --licensekey YOUR_LICENSE_KEY --project-name my-project-L2M
```

### `check_project_sync.py`

Works on the `NBC/` stage, UAT and prod folders. Always pass `--repo-root ..`, because its default is
the script's own folder.

```bash
# Report missing projects and setting differences between environments
python3 check_project_sync.py check --repo-root .. --folder log-projects

# Add missing json_key entries across environments
python3 check_project_sync.py sync-json-keys --repo-root .. --dry-run

# Apply a template's settings to the listed projects, in one environment
python3 check_project_sync.py apply-master --repo-root .. --env uat \
  --master path/to/log_template.tf --project-list path/to/projects.json --dry-run

# Create only the files that are missing for the listed projects
python3 check_project_sync.py create-missing --repo-root .. --env uat \
  --project-list path/to/projects.json \
  --master path/to/log_template.tf --master-settings path/to/l2m_template.tf --dry-run
```

`--project-list` is a JSON file of base names: `{"log_projects": ["adobe", "akamai"]}`. Remove
`--dry-run` to write. `generate-l2m-projects` overwrites existing L2M files; use `create-missing` to
fill gaps only. See `--help` for `apply-l2m-master`, `--frequency` and `--target-dir`.

### `sync_stage_test_infra.py`

Adds `json_key_settings` missing from either `NBC/NBC Stage/Stage Infra` or `Test Infra`. Keys that
exist in both with different settings are reported, not changed.

```bash
python3 sync_stage_test_infra.py check
python3 sync_stage_test_infra.py sync --dry-run
python3 sync_stage_test_infra.py sync
```

### `sort_json_keys.py`

`python3 sort_json_keys.py` sorts `json_key_settings` in every file under `TerraformFiles/`, in
place. It takes no options.

### `poll_new_l2m_projects.py`

> **Changes live systems.** Without `--dry-run` it checks out and pulls `main`, creates L2M projects
> in InsightFinder with `terraform apply -auto-approve`, pushes a branch and opens a PR.

```bash
python3 poll_new_l2m_projects.py --alias nbcuat-stageinfra --dry-run
```

Runs for aliases with `poll_enabled: true`, or those given with `--alias`. `--force` ignores
`poll_interval_minutes`. Needs `terraform`, `git` and an authenticated `gh`, plus the
`master_*_template` fields.

### `setup_l2m_settings.py`

> **Changes live projects**, and has no dry-run.

Set `HOST`, `USERNAME` and `PASSWORD` at the top of a local copy, and do not commit them. Then:

```bash
python3 setup_l2m_settings.py --project "my-project-L2M"
python3 setup_l2m_settings.py --folder "/path/to/l2m-projects"
```

## Troubleshooting

| Message or symptom | Cause and fix |
|--------------------|---------------|
| `targets file not found` | Create `sync_targets.yaml` ([step 3](#3-create-sync_targetsyaml)) or pass `--targets` |
| `unknown alias` | Run `list`. The command is `sync-` plus the alias exactly as shown |
| `missing/blank 'licensekey'` or `username/licensekey not filled in` | Fill in that entry; `--dry-run` needs credentials too |
| `system '...' not found among N owned system(s)` | `system_name` must match the display name, and `username` must own the system on that `base_url` |
| `project(s) not found in system` | Use the exact, case-sensitive project name |
| `No matching projects — skipping system` | The project's type is not in `project_types` |
| `--project ... not allowed with argument --system-settings-only` | Run the two separately |
| `--system-settings-only/--project only apply to systems aliases` | ServiceNow and Slack aliases only accept `--current-only` |
| A new project was not added | Expected with `--current-only`. Use `--project <name>` or a full sync |
| Large diffs that only reorder entries | `pip install python-hcl2` |
| Unformatted output | Install the `terraform` CLI |
| `(output_dir MISSING)` in `list` | The scripts are not directly under the Terraform repo root ([step 1](#1-put-the-scripts-inside-the-terraform-repo)) |
| SSL errors with a self-signed certificate | Add `--no-ssl-verify` |

## Handling credentials

This repository is public.

- Never commit `sync_targets.yaml`, `config.local.yaml`, or real values in `config.yaml`,
  `sync_targets.example.yaml` or `setup_l2m_settings.py`.
- When an API request fails, the scripts print an equivalent `curl` command to help debugging. It
  may include the license key, so redact logs before sharing them.
- Review generated files before committing: they can contain Slack webhooks, email addresses and
  customer project names.
- Install the Gitleaks pre-commit hook described in the [main README](../README.md#gitleaks-setup).
- If a key is ever committed, rotate it. Deleting it in a later commit is not enough.
