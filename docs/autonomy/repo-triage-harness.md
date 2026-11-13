# Hermes Repo/WIP Triage Harness (nick-core)

Pre-dispatch proof layer for any repo work Hermes routes to Claude/Codex workers.
Written 2026-07-06. Companion to `approval-matrix.md` (lane/action-class vocabulary is
shared) and the agent-dispatch preflight in `~/CLAUDE.md`. Slice-1 implementation lives in
`scripts/repo_triage/` (see §7).

Design rule: **nothing is dispatched on belief.** Every fact a worker needs to be safe —
which checkout, which base SHA, how dirty, who holds truth, which docs govern — is proven
by a tool, written to an artifact, and stale after ~10 minutes.

---

## 1. Failure modes → controls

| # | Failure mode (all observed on this machine) | Control |
|---|---|---|
| F1 | Wrong checkout — hermes-agent has 12 checkouts at 7 commits; TEC-Engagement exists twice | Registry canonical + duplicate scan by **origin URL + root-commit fingerprint**, never by directory name (KVS-SEO's dir ≠ its remote `kvs-commerce-brain`) |
| F2 | Stale branch — SteamTicket parked on `ios-bundle-iap`; jaxnoah-guards 1458 behind origin/main | Mandatory fetch + ahead/behind proof; write lanes rebase onto the proven base SHA in a fresh worktree |
| F3 | Dirty tree — WIP entangled with worker edits | Write lanes get `WORKTREE_REQUIRED` unless every dirty path is declared via `--expect-dirty`; harness never stashes/cleans |
| F4 | Unclear source of truth (GitHub vs Mac mini vs MacBook) | `source_of_truth` per registry entry; `macbook` SOT degrades reads, blocks writes until probed; no-remote repos flagged as sole-copy |
| F5 | Missing AGENTS/CLAUDE/README intake | SHA256 manifest in ticket; worker's first output must quote one binding constraint per doc or it fails intake |
| F6 | Unverified worker self-reports | Receipts + independent reviewer re-runs DoD; author never certifies; prose without artifacts = not done |
| F7 | Blocked auth → hang or hallucinated success | All git calls run with `GIT_TERMINAL_PROMPT=0`, batch-mode SSH, timeouts; failures are classified (auth/network/timeout) and degrade or block — never "assume fresh" |
| F8 | Accidental ship | `ship` lane returns BLOCKED unconditionally; reviewer runs a ship-gate sweep proving nothing left the machine |

## 2. Lanes

Request classifier maps every incoming ask to exactly one lane. Ambiguous → `propose`
(proposal-first default).

| Lane | Action class (approval-matrix) | Default posture |
|---|---|---|
| `read` | `read_only` | Proceed; staleness/dirtiness recorded as flags |
| `propose` | `local_draft` | Work in a worktree; deliverable is a patch + receipt, nothing applied |
| `local_edit` | `local_code_patch` | Requires verbatim approval quote in ticket; worktree unless clean+current or `--expect-dirty` names the WIP |
| `ship` | push/PR/merge/deploy | **Never autonomous.** Triage blocks; controller prepares an approval card |

## 3. Pipeline

```
request → classify(lane) → repo_triage.py proofs → verdict gate → ticket packet
       → controller creates worktree (if required) → dispatch worker (template)
       → worker intake echo → work → receipt.json + artifacts
       → independent reviewer re-runs DoD → review.json → final receipt
       → (ship only) approval card to Nick → execute on per-instance yes
```

`repo_triage.py` exit codes are the machine contract:
`0 PROCEED · 2 BLOCKED · 3 DEGRADED_READ_ONLY · 4 WORKTREE_REQUIRED` (1 = tool crash).

## 4. Controller checklist (exact, per dispatch)

- [ ] C0 Classify request → lane; ambiguous → `propose`. Record one-line rationale.
- [ ] C1 `python3 scripts/repo_triage/repo_triage.py <repo> --lane <lane> --task <slug>`
      (add `--expect-dirty <path>` only when the task *targets* that WIP).
- [ ] C2 Exit 2 → stop; resolve the named blocker (registry stub, clone proposal,
      auth fix, Nick question). Never hand-wave past a block.
- [ ] C3 Read `identity.json`: duplicates acknowledged? ahead/behind sane? warnings triaged?
- [ ] C4 Exit 4 → run the `worktree_cmd` from `ticket.md` verbatim; nothing else.
- [ ] C5 Fill every TODO in `ticket.md`: task_statement, allowed_actions,
      approval_scope + verbatim approval_quote (local_edit), dod_commands, reviewer, timebox.
- [ ] C6 Gate check: lane vs approval scope per `approval-matrix.md`. `ship` → park + card.
- [ ] C7 Dispatch worker with `templates/worker_prompt.md`, placeholders filled from ticket.
- [ ] C8 Verify the intake echo (HEAD match + one quoted constraint per governing doc)
      arrived as the worker's FIRST block. Missing/wrong → kill, don't negotiate.
- [ ] C9 On completion: collect `receipt.json` + artifacts. Worker prose is not evidence.
- [ ] C10 Dispatch reviewer (different session/engine) with `templates/reviewer_prompt.md`.
- [ ] C11 REJECT/NEEDS_CHANGES → back to worker with narrowed DoD (retry budget 2), or fail
      the ticket. On worker `error_max_turns`/timeout/auth-block: inspect artifacts + git
      state first, classify, then resume-or-retry — never accept the self-report.
- [ ] C12 Write final receipt to artifact dir; retain worktree until receipt accepted;
      any push/PR desire → approval card, stop.

## 5. Worker Ticket Packet — field reference

Generated into `ticket.md` by triage; controller fills TODOs. Fields:
`ticket_id · created_utc · lane · action_class · verdict` — header;
`repo_key · canonical_path · origin_url · source_of_truth · repo_fingerprint_root_commit ·
observed_head_sha · observed_branch` — identity proof;
`fetched · base_ref · base_sha · behind_base · ahead_of_base` — freshness proof;
`dirty_total · dirty_breakdown · expect_dirty_declared` — dirty-state proof;
`duplicate_checkouts · linked_worktrees` — shadow inventory;
`governing_docs[{path, sha256}]` — intake manifest;
`workspace_branch · worktree_cmd` — exact workspace recipe;
`task_statement · allowed_actions · approval_scope · approval_quote · dod_commands ·
artifact_dir · timebox_minutes · retry_budget · reviewer · forbidden_actions` — controller
contract.

## 6. Retry / fallback rules

- **Duplicate checkouts:** registry canonical always wins; shadows are listed, never used.
  Ambiguous canonical (e.g. `tec-engagement`) stays `canonical_path: null` → BLOCKED until
  Nick picks once; the answer is cached in the registry. Ask-once, never re-ask.
- **Stale local clone:** fetch, then base the worktree on the *fetched* origin SHA (proved in
  T7). Local branch is never "close enough" for write lanes.
- **Dirty tree:** never auto-stash/reset/clean. Side worktree is the fallback. Working *on*
  the WIP itself requires `--expect-dirty` declaring every dirty path prefix.
- **MacBook-current repos (`source_of_truth: macbook`):** reads degrade with a probe
  instruction (`ssh <macbook> git rev-parse HEAD && status --porcelain` over Tailscale);
  writes block until the MacBook state is proven or SOT is moved. Unreachable MacBook never
  silently promotes the local copy.
- **Blocked auth:** classified (auth/network/timeout), max 2 retries, then degrade
  (read/propose) or block (write). The harness never fixes credentials itself — that's a
  card for Nick. Auth failure never downgrades into "assume remote unchanged".
- **Worker failure (`error_max_turns`, timeout, no result):** artifacts + git state are the
  ground truth; classify, then resume same session or fresh compressed retry with narrower
  DoD; retry_budget 2, then fail loudly.

## 7. Slice-1 contents (all local, nothing wired into the runtime)

```
scripts/repo_triage/
  repo_triage.py           proof generator + gate evaluator (stdlib-only, read-only + fetch)
  repo_registry.json       canonical-source registry, seeded with 8 real repos
  templates/worker_prompt.md
  templates/reviewer_prompt.md
  test_repo_triage.sh      12 acceptance scenarios, 28 assertions, hermetic fixtures
docs/autonomy/repo-triage-harness.md   this doc
```

Run tests: `bash scripts/repo_triage/test_repo_triage.sh` (expects `RESULTS: 28 passed, 0 failed`).
Artifacts land in `~/HermesCommandCenter/workspaces/repo-triage/<ticket_id>/` by default.

Slice 2 (not built): live MacBook SSH probe, kanban/approval-card integration
(`hermes_cli/autonomy`), controller wrapper that fills+dispatches tickets end-to-end,
registry entry for every repo Nick names, `git worktree prune` housekeeping card.

## 8. Known registry debts (surface on first use, by design)

- `tec-engagement`: two clones, canonical undecided → triage blocks with the question.
- `soundshed`: not cloned locally; `origin_match` is a guess — confirm URL at first clone.
- `hermes-agent` `default_base: origin/main` measures against NousResearch upstream
  (currently ~1458 ahead of local lineage); if Nick's fork-style branch lineage is the real
  base, point `default_base` at it once and the ahead/behind numbers become meaningful.
