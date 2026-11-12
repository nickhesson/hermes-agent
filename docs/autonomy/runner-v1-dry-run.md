# Autonomy Runner v1.1 Dry-Run

`hermes autonomy runner` is a local, dry-run-only planner for Nick's autonomy
loop. It reads the latest accepted autonomy snapshot and the active board-store
Kanban DB in read-only mode.

## Candidate listing

Use the candidate list before repeated manual dry-runs so Nick can choose a
non-top eligible card safely:

```bash
hermes autonomy runner candidates \
  --profile nick-core-native \
  --output-dir /path/to/candidate-list
```

The command prints JSON to stdout and, when `--output-dir` is supplied, writes:

- `autonomy-runner-candidates.json`
- `autonomy-runner-candidates.md`

Both files are private mode `0600`.

Each listed candidate includes capped, redacted summaries only:

- candidate ID
- title
- current bucket/status and source
- rank/order
- action class preview
- research-first preview
- deep/Fable escalation preview
- eligibility reason
- gating reason

It does not include raw task blobs or secrets.

## Dry-run selection

```bash
hermes autonomy runner dry-run \
  --profile nick-core-native \
  --output-dir /path/to/runner-receipt
```

Optional flags:

- `--card-id <id>` selects one specific task only if it is currently eligible.
- `--source latest-snapshot` is the only v1.1 source.
- `--no-model-calls` is the default and only supported behavior.
- `--max-candidates 1` is the default and only supported selected candidate count.

If `--card-id` is missing or ineligible, dry-run fails safely by writing a
blocked/no-selection receipt. It does not force unsafe auto-continue. If the
selected card is high-stakes, the normal action classes and gates remain intact
(for example `FORBIDDEN_WITHOUT_SCOPE` routes to `BLOCKED`).

Dry-run receipts now include:

- selected candidate
- `candidate_count`
- capped top eligible candidate summaries with IDs
- enough redacted information to choose a different candidate next

## Safety Contract

Runner v1.1 performs no mutation. It does not write Kanban, sidecar DBs, cron,
runtime/config/MCP/provider/gateway files, dashboard actions, or external
services. It performs no model calls. The only writes are candidate-list or
dry-run receipt files under the requested output directory, with mode `0600`.

## Receipt Contents

The dry-run receipt records:

- source snapshot path, mtime, and acceptance status
- Kanban board/source/DB path, read-only freshness result, and table counts
- exactly one selected task or `NO_ELIGIBLE_TASK`
- capped eligible candidate summaries with IDs
- action class: `READ_ONLY`, `LOCAL_WORKTREE_SAFE`, `APPROVAL_CARD`,
  `ASK_NICK`, `BLOCKED`, or `FORBIDDEN_WITHOUT_SCOPE`
- research-first and Fable/deep-reasoning requirements
- route labels only: GPT-5.5 High planner, Codex implementation lane, Claude
  review lane, Fable 5 escalation lane, `ASK_NICK`, or `BLOCKED`
- proposed plan, verification plan, rollback plan, stop conditions, and the
  exact Nick decision needed
- empty mutation proof arrays for dashboard actions, DB writes, cron changes,
  runtime changes, and model calls

If the latest snapshot is missing, stale, or conflicts with the active board
source, the command still writes a blocked dry-run receipt and stops.
