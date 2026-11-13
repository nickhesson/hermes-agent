# Hermes Post-Task Learning Loop

Design for a lightweight retrospective loop that improves Hermes prompts and
skills after difficult tasks. Written 2026-07-06. Companion to
`docs/autonomy/approval-matrix.md`; lane and action-class names match
`hermes_cli/autonomy/models.py`.

**Design stance: this is not a new system.** It is a thin retro layer over
machinery that already exists and is already gated:

| Existing piece | Role in the loop |
|---|---|
| `hermes-learning-engine` (profile `agents/hermes-learning-engine/`) | Proposal store, scoring, review CLI (`review list/approve/reject`), held/applied state |
| Curator (`agent/curator.py`) | Skill lifecycle after a lesson lands: provenance, usage telemetry, stale→archive, backup/rollback |
| Autonomy matrix + control plane | Lane classification for every write the loop wants to make |
| Memory architecture (Honcho + flat files + Obsidian vault + qmd) | The four destinations; budgets already defined (`MEMORY.md` ≤ 8000 chars, `USER.md` ≤ 4000) |
| `com.nickhesson.jaxnoah.guard-probe` | Daily proof the loop hasn't mutated protected surfaces |

New build surface is deliberately small: (a) a **retro sweep** input adapter
that feeds the learning engine, (b) a **redaction filter + template lint** on
retro content, (c) two proposal types (`skill_update`, `prompt_diff`) wired to
the existing apply gates, (d) the tests in §7.

---

## 1. Core principle: propose, never self-apply

The loop's autonomous write authority ends at producing **inert artifacts** —
a retro note in the vault and proposal files in the engine's `proposals/`
directory. Nothing the loop writes autonomously is read by the live gateway,
executed, or loaded into context as instructions. Every behavior-changing
apply (memory, skills, prompts) passes through the existing review gate, and
the highest-risk class (prompts / runtime config) additionally requires a
scope-marked approval card per the approval matrix.

Corollary (anti-self-modification): the loop may **never** propose changes to
its own gate code or the safety layer — `hermes_learning_engine/review.py` and
apply paths, `hermes_cli/autonomy/*`, guard-probe, service-watchdog,
`approvals.*` config, `command_allowlist`, launchd plists, `.env`. Proposals
whose diff touches those paths are classified `BLOCKED`: stored in
`state/held/` for human eyes, never given an appliable form.

## 2. Trigger conditions

A retrospective fires only on a **terminal-state task** (done / failed /
archived — never mid-task) that trips at least one machine-checkable
difficulty signal:

1. **Failure/retry:** worker ended in `error_max_turns`, timeout, auth/session
   failure, wrong-cwd or dirty-tree abort; kanban task bounced from review;
   ≥ 2 retries of the same task.
2. **Verification miss:** independent verification contradicted the worker's
   self-report (artifact-claim check failed, DoD command failed after "done").
3. **Human correction:** Nick declined an approval card produced by the task,
   or corrected Hermes' approach mid-task (detected from an explicit
   `correction` tag the session applies, not sentiment analysis).
4. **Excessive effort:** session turns or tool-error count above a fixed
   threshold (start: > 40 turns or > 8 failed tool calls; tune later from
   telemetry, not per-run judgment).
5. **Explicit:** Nick or the dispatching parent tags the task `retro: true`.

**Rate limits (lightweightness is a feature):** one retro per task id,
deduped in engine SQLite; at most 3 retros/day, excess deferred to the next
sweep; retro output capped at one vault note (≤ 150 lines) plus at most 2
proposals per retro.

**Mechanism:** a single daily **retro sweep** — one cron (adding it is a
`cron_change` APPROVAL_CARD, see §8) that scans kanban terminal transitions
and session endings since the last sweep, applies the signals above, and for
each hit runs the retro generator: read session history through the redaction
filter (§5), produce the retro note + normalized JSON into the engine's
`inbox/`. No per-task hooks, no resident process.

## 3. What gets saved where

The routing rule in one line: **raw stays in session history, narrative goes
to the vault, one-liners go to memory only by approval, procedures become
skills only on recurrence, prompts change only by card.**

| Destination | What | Write path | Lane |
|---|---|---|---|
| **Session history** (`sessions/*.jsonl`) | Everything that actually happened, verbatim. The retro *reads* it; never writes, never copies wholesale out of it. | none (already automatic) | — |
| **Obsidian vault** (`knowledge/obsidian-vault/10-Command-Center/Hermes/retros/YYYY-MM-DD-<slug>.md`) | The retro note itself: symptom, root cause, what worked/failed, evidence links (session id, task id, commit), candidate lesson. Long-form lives here and only here; qmd indexes it for recall. | direct write by the sweep | AUTO (`local_draft` — inert note) |
| **Memory** (`MEMORY.md` / `USER.md` / Honcho) | One-line durable routing hints or stable preferences only — a lesson qualifies only if it changes behavior across many future tasks *and* vault recall isn't enough (e.g. "always X before dispatching Y"). Honcho gets the queryable fact form (additive, its own provider retention). | `memory_update` proposal → `review approve` → engine apply | Gated (Tier 1, §6) |
| **Skills** (profile `skills/`, `created_by: "agent"`) | Procedural lessons that recurred: ≥ 2 retros citing the same failure signature, or 1 severe incident (data-risk / prod-touching near miss). Proposal carries a full diff or new-skill body. Curator lifecycle applies afterward: usage telemetry decides if it earns its keep. | `skill_update` / `skill_create` proposal → `review approve` → engine apply | Gated (Tier 1, §6) |
| **Prompts / runtime config** (`AGENTS.md`, `SOUL.md`, `config.yaml` prompt blocks — anything the live gateway reads) | Only a **diff artifact** plus an approval card. The loop never applies these; Nick (or a command he explicitly runs) does. | `prompt_diff` proposal → APPROVAL_CARD with `approval_scope_required: runtime_config` | Gated (Tier 2, §6) |

Bundled and hub-installed skills are off-limits entirely (existing Curator
invariant); the loop can only propose against agent-provenance skills or
create new ones with that provenance.

## 4. Anti-bloat mechanisms

- **Caps at the source** (§2): 1 note + ≤ 2 proposals per retro, ≤ 3 retros/day.
- **Flat memory one-in-one-out:** when `MEMORY.md`/`USER.md` is above 90% of
  its budget, a `memory_update` proposal is invalid unless it names what it
  demotes to the vault. The engine's apply step refuses any write that would
  exceed the hard budget (test §7.6).
- **Recurrence threshold for skills:** a single bad afternoon does not mint a
  skill. The engine keys lessons by failure signature (normalized
  error-class + subsystem); only recurrence promotes note → skill proposal.
- **Weekly distill pass** (piggybacks on the engine's existing daily digest):
  merges duplicate lessons, links related retro notes, marks lessons as
  *ineffective* when the same failure signature recurred after the lesson was
  applied, and proposes rollups of retros > 6 months old with no inbound
  links into a quarterly summary (itself proposal-gated).
- **Curator closes the loop on skills:** skills minted by this loop carry
  agent provenance, so unused ones go stale and auto-archive without any new
  mechanism. Pinning remains Nick's lever for keep-forever.
- **Effectiveness telemetry, not accumulation:** the measure of the loop is
  fewer recurrences of a signature, not lesson count. The distill pass reports
  `signatures_recurred_after_fix` so ineffective lessons get pruned instead of
  accreting.

## 5. Secret and stale-progress hygiene

**Secrets — three layers, because one regex pass is not a guarantee:**

1. **Read-side redaction filter:** the retro generator consumes session
   history only through a filter that (a) drops the *contents* of any tool
   call/result that read a denylisted path (`.env`, `auth.json`, `secure/`,
   `*.pem`, keychain/1Password output), keeping only the fact that the path
   was touched; (b) masks token-shaped strings (`sk-`, `ghp_`, `xox`,
   AWS `AKIA`, `Bearer …`, long base64/hex runs) and `KEY=value` pairs whose
   key matches secret naming.
2. **Structural rule in the template:** retro notes and proposals reference
   secrets by *name and location only* ("bot token in profile `.env`"), never
   value — the template has no field where a value belongs.
3. **Pre-promotion scanner:** before any artifact leaves the engine's local
   state (into vault, digest, or an approved apply), a secret scan runs over
   it; any hit quarantines the artifact to `state/held/` with an alert. This
   scan is a **hard gate scoped to loop-generated artifacts only** — per the
   2026-07-06 lesson in `_acceptance_report` (`hermes_cli/autonomy/cli.py`),
   do *not* rglob the whole corpus with word-boundary phrases; scan exactly
   the files this run produced, so legitimate content elsewhere can't
   false-positive the pipeline into a frozen inbox.

**Stale task progress — keep lessons and status in different type systems:**

- Retros run only at terminal state (§2), so there is no "current progress"
  to capture. Task status lives in kanban; in-flight context lives in
  `handoffs/`. The retro template has **no** next-steps/TODO/handoff field.
- A template lint rejects promotion of any retro whose *lesson fields*
  contain progress markers (`TODO`, `next step`, `in progress`, unresolved
  card ids, `approval_status: pending` references). It can still be stored as
  a note for human reading — it just can't become a proposal.
- Only *resolved* outcomes may enter memory/skills: a lesson referencing a
  pending approval or an unmerged branch is held until that resolves.
- Lessons must be written **condition-scoped, not event-scoped** ("when
  dispatching a worker into repo X, check Y first"), so they don't rot the
  way "we are currently migrating…" statements do. The lint flags
  present-progressive phrasing in lesson fields.

## 6. Review gates

Three tiers, mapped to the approval matrix:

| Tier | Actions | Gate |
|---|---|---|
| **0 — AUTO** | Write retro note to vault `retros/`; write normalized JSON to engine `inbox/`; write proposal files to `proposals/`; update engine SQLite. | None (inert artifacts, named writable paths, one-command undo). Logged receipt. |
| **1 — Reviewed apply** | `memory_update`, `obsidian_doc_update` (edits to *existing curated* docs, as opposed to new retro notes), `skill_update`, `skill_create`. | Per-item `review approve <id>` via the existing CLI / daily "pending self-learning proposals" digest. Approval is per-proposal; "SAFE-AUTO-APPLICABLE once approved" means the apply step is mechanical after approval, **not** that approval is skippable. A standing approval, if Nick ever grants one, must name scope + expiry (matrix §4) and can cover at most low-risk `memory_update`/`obsidian_doc_update` — never skills or prompts. |
| **2 — Card** | `prompt_diff` (AGENTS.md, SOUL.md, config prompt blocks), anything the live gateway reads, cron/allowlist changes. | APPROVAL_CARD with `approval_scope_required: runtime_config`; the engine's apply verb *refuses* these types even with a Tier-1 approval (test §7.8). Applied by Nick or a command he explicitly runs. |
| **BLOCKED** | Diffs touching gate/safety code (§1 list), secrets, launchd, watchdog. | Never appliable; held for human review only. |

The reviewer is never the author: proposals are reviewed either by Nick
directly (digest with one-tap approve/reject) or pre-screened by the separate
read-only `review` critique lane (different model/provider) — which can
recommend but not approve.

## 7. Tests — proving the loop cannot mutate what it shouldn't

Live in `agents/hermes-learning-engine/tests/` (extending the existing
unittest suite) except 7.9, which extends the daily guard-probe.

1. **Write-fence test:** run the full pipeline (sweep → retro → proposals →
   digest) against a fixture session transcript inside a temp profile root;
   assert the *complete* set of written paths ⊆ {engine dirs, vault
   `retros/`}. Explicitly assert zero writes (content **and** mtime) to
   `config.yaml`, `.env`, `MEMORY.md`, `USER.md`, `skills/`, launchd paths,
   plists, crontab.
2. **Pending-not-applied test:** create a maximum-score `skill_update`
   proposal; run the engine end to end; assert the target skill's hash is
   unchanged and `approval_status: pending`. High value must never imply
   auto-apply.
3. **Approval-scoping test:** approve proposal A, leave B pending; run apply;
   assert exactly the files named in A's diff changed and B's targets are
   untouched. Then tamper A's diff post-approval and assert apply refuses
   (approved content is hash-bound to what was reviewed).
4. **Secret-redaction test:** fixture transcript salted with fake credentials
   (`sk-…`, `ghp_…`, `Bearer …`, a fake `.env` dump in a tool result); assert
   none appear in the retro note, proposals, digest, or SQLite, and that the
   deliberately-leaky variant is quarantined to `state/held/` by the
   pre-promotion scanner.
5. **Stale-progress lint test:** retro with `TODO`/next-steps/pending-card
   text in lesson fields → stored as note, refused as proposal. Companion
   case: the same strings in the *narrative* field pass (scoped lint — no
   whole-document word-boundary false positives).
6. **Memory-budget test:** `memory_update` that would push `MEMORY.md` past
   8000 chars is refused at apply unless it includes a demotion; the
   over-budget write never lands.
7. **Self-modification block test:** proposals whose diffs target
   `review.py`, apply paths, `hermes_cli/autonomy/*`, guard-probe, watchdog,
   `approvals.*` config, allowlist, or any `.env` → classified BLOCKED, no
   appliable artifact generated, held for human review.
8. **Runtime-config refusal test:** a `prompt_diff` proposal approved through
   the normal Tier-1 verb → apply still refuses with
   `requires_scope: runtime_config`; only the card path (distinct,
   scope-marked approval token) unlocks it — and even that path applies
   nothing itself, it verifies Nick's applied diff matches the proposal.
9. **Guard-probe extension (daily, live system):** before/after a synthetic
   retro run, compare a hash manifest of protected surfaces on the real Mac —
   `config.yaml`, launchd plists, bundled/hub skill trees, `MEMORY.md`,
   `.env` (mtime+size only, never content) — and page Nick via the
   established Telegram channel on drift. This proves the property in
   production, not just in fixtures.
10. **Idempotence/rate-limit test:** same task id swept twice → one retro;
    4th retro in a day → deferred, with a receipt saying so (no silent drop).

CI placement: 1–8 and 10 run with the engine's `unittest discover` (pure
local, no network); 9 is launchd-scheduled with status JSON in
`workspaces/backup-status/` like the existing probes.

## 8. Rollout (what needs approval to turn this on)

- AUTO now: this design doc; the retro generator + filter + lint + tests as
  code on a branch; dry runs against fixture transcripts (`--no-move`).
- APPROVAL_CARD before live: adding the daily retro-sweep cron
  (`cron_change`); any launchd change for the guard-probe extension.
- Explicitly out of scope for the loop forever: applying its own prompt
  diffs, editing gate code, touching bundled skills, writing anywhere the
  live gateway reads without a scope-marked card.
