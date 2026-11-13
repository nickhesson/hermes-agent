# Hermes project assessment — 2026-09-07 MDT

> **Scope correction:** This audit covers the older `/Users/hermes/HermesProjects/repos/hermes-agent` checkout at `c1385dfbe4`, which the agentbridge launcher references. It does **not** audit Nick-Core's current gateway checkout. The NARROW recommendation and test totals below apply only to the audited tree; they are withdrawn as a verdict on current Nick-Core. See `runtime-scope-correction.md`. No patch was applied to the current Nick-Core checkout.

Recommendation for the older audited checkout only: **NARROW**. Continue using and developing the shared Hermes runtime; concentrate the next release on reproducible builds, session reliability, and evidence tying a tested revision to a running service. Keep the local autonomy runner at dry-run scope until its CLI integration is complete. There is no repository evidence justifying a pivot or killing the core product. This is an engineering recommendation, not a measured business-return forecast.

## Scope and evidence standard

Audit baseline: local `main`, HEAD `c1385dfbe4`, 6,240 tracked files. This is an end-to-end architectural and risk-based inspection, not a line-by-line review of every adapter or a comprehensive security certification. The tree already contained 11 modified tracked files and 699 untracked status entries, including 694 JavaScript files under app source trees, local autonomy work, and triage scripts. Existing changes were preserved. No commit, merge, deployment, restart, provider request, scheduled job, or production data mutation was performed.

**Verified** means read from current repository/filesystem evidence or exercised by a stated test. **Inference** means a reasoned conclusion with incomplete runtime evidence. **Unknown** means not established by this audit. Test success is local evidence, not production proof. Temporary aiohttp test servers are distinct from live Hermes services.

## Intended outcome and architecture

Verified intent from README.md and AGENTS.md: a personal agent with persistent memory and skills, callable through terminal, messaging, desktop, and editor surfaces, with scheduled work and delegated execution. Product breadth belongs in adapters, CLI commands, gated tools, and plugins; the core should preserve a stable conversation prefix and avoid expanding every model request unnecessarily.

The implementation supports that structure:

| Stage | Implementation and data flow | Evidence boundary |
|---|---|---|
| Entry surfaces | `cli.py`; `gateway/run.py` plus platform adapters; `tui_gateway/server.py`; `acp_adapter/server.py` | Gateway, TUI backend and ACP call the same AIAgent conversation API. Platform UX remains separate. |
| Desktop | Electron shell → headless `hermes serve` → WebSocket/JSON-RPC → TUI gateway → AIAgent; React/nanostores own desktop UI | `apps/desktop/README.md`, Electron backend-command code, `apps/shared` transport, TUI call sites. No native installer was exercised. |
| Dashboard/TUI | Dashboard embeds PTY-backed TUI; Ink uses Python JSON-RPC. Dashboard also serves supporting APIs | `hermes_cli/web_server.py`, `hermes_cli/pty_bridge.py`, `ui-tui`, AGENTS.md. This is distinct from desktop React chat. |
| Conversation engine | `run_agent.py:AIAgent.run_conversation` forwards to `agent/conversation_loop.py`; prompt assembly, provider calls, retries, compression, tool results and persistence form the loop | Loop implementation is now extracted; AGENTS.md's description placing the loop inside run_agent.py is stale. |
| Context and memory | Profile-aware configuration + context/skills + persisted session history → assembled/cached prompt; memory providers and context engines extend behavior | `agent/prompt_builder.py`, `agent/memory_manager.py`, `plugins/context_engine`, `hermes_constants.py`. Sanitization exists; no claim of perfect prompt-injection prevention. |
| Tool execution | Discovery and toolsets → model schemas → `model_tools.py` → `tools/registry.py` dispatch → tool/backend | Registry catches execution errors; terminal approval is a separate boundary in `tools/approval.py`, with context-local session identity. Plugin code remains a trust boundary. |
| Persistence | SessionDB stores sessions/messages and FTS recall in profile-aware SQLite; WAL with filesystem fallback | `hermes_state.py`; 342 storage tests passed. This does not prove backup recoverability or production database integrity. |
| Scheduling | Cron job state → locked scheduler tick → advance recurring next-run state → agent/script work → result/delivery | `cron/jobs.py`, `cron/scheduler.py`. Advancing before execution intentionally avoids duplicate fires; it is not an exactly-once delivery guarantee. |
| Local autonomy | Snapshot + read-only Kanban SQLite → eligibility/ranking/classification → dry-run plan and receipts | `hermes_cli/autonomy/runner.py`, `kanban_readonly.py` (`mode=ro`), `runner_receipts.py`. This planner is not autonomous execution. |

Configuration has multiple loaders (CLI defaults, CLI command loader, gateway YAML). That creates a propagation boundary worth testing when changing settings; it is not itself a confirmed defect. Provider APIs, remote execution backends, messaging delivery, plugins and local filesystem tools extend the trust and failure boundary beyond this repository.

## Findings ranked by operational risk and expected ROI

ROI is qualitative: expected avoided failures relative to implementation/verification effort. No revenue, adoption, cost savings, or success-rate metrics were available.

| Rank | Risk / ROI | Finding, evidence and action |
|---|---|---|
| 1 | High / High | **Verified build-integrity defect, fixed locally.** Desktop `tsc -b` permitted renderer emission beside TS sources. Real Vite resolution chose `src/lib/storage.js` over `storage.ts`. With 694 emitted JS siblings present, subsequent TS fixes could be typechecked while stale JS was bundled. Restore renderer noEmit, preserve Electron declaration emission explicitly, and prefer TS/TSX during extensionless resolution. Regression checks now run in desktop-build CI. |
| 2 | High / High | **Verified release provenance gap.** Current tree mixes existing API/timeouts/TUI changes, local autonomy work and generated files. A clean commit cannot describe this tested tree. Preserve and separate contributions before release; never blanket-stage the checkout. This audit does not certify the other existing diffs for merging. |
| 3 | Medium / High | **Verified documented command does not execute.** `docs/autonomy/runner-v1-dry-run.md` advertises `hermes autonomy runner candidates` and `dry-run`; `hermes_cli/autonomy/cli.py:add_parser` registers only `snapshot`, and `cmd_autonomy` only dispatches snapshot. Two real parser tests fail, while 24 runner tests pass. Completing this requires parser, dispatch and top-level profile-argument handling (`hermes_cli/main.py`), with real CLI isolation tests. Deferred as integration of pre-existing unfinished feature work, beyond the smaller build correction selected here. |
| 4 | Medium / High | **Verified consultation unavailable; cause unknown.** `hermes_ask` returned `ACTIVE_RUN_EXISTS`, no run_id and no answer. Listener existence is not usable consultation. Obtain completion/recovery evidence through the owning task; do not stop another task's run or reconfigure the bridge. No current Hermes operating verdict was recovered. |
| 5 | Medium / Medium | **Production evidence incomplete.** LaunchAgent configuration references this checkout's `.venv/bin/hermes`; PID 10995 listens on 127.0.0.1:8650 with the agentbridge profile as cwd. A separate `~/.hermes/hermes-agent` tree exists at `4d22b8293`. These are verified facts, but they do not establish loaded module revision, restart time, active Nick-Core revision, or that local changes reached a running process. Record revision, environment, restart and safe functional smoke receipt when a release is approved. |
| 6 | Medium / Medium | **Verified bundle warning; performance impact unmeasured.** Vite emits a 27,795,907-byte main JS asset (~5.97 MB gzip), exceeding the configured 25,000 kB threshold. Single-chunk output is intentional to limit packaging pressure. Measure cold start, memory and installer behavior before changing chunk strategy; raising the warning ceiling would not establish acceptable performance. |
| 7 | Low / High | **Documentation drift.** AGENTS.md locates the conversation loop in run_agent.py, while current code forwards to agent/conversation_loop.py. Some Electron path references still use .cjs although sources are .ts. Use current entrypoints when debugging and refresh contributor documentation in a separate bounded edit. |

No critical exploitable vulnerability was established by this inspection. Passing selected boundary tests does not prove all tool/plugin paths safe.

## Changes made

Only these code/build changes belong to this audit:

- `apps/desktop/tsconfig.json`: renderer `noEmit: true`.
- `apps/desktop/tsconfig.electron.json`: explicit `noEmit: false` preserves referenced project output in its existing build directory. Git history shows noEmit was removed during the Electron TypeScript migration; blindly restoring it through inheritance would break that project.
- `apps/desktop/vite.config.ts`: extensionless TS/TSX resolution precedes JS, protecting already-populated source checkouts without deleting user files. JS-only modules still resolve.
- `apps/desktop/scripts/source-build.test.mjs`: real TypeScript emit and real Vite resolver checks using temporary fixtures, including Electron declarations and JS-only compatibility.
- `.github/workflows/typecheck.yml`: run those checks before desktop build.

Existing generated files were retained. This patch protects desktop resolution; it is not a repository-wide cleanup or a guarantee for arbitrary third-party resolvers. No provider settings, prompt schema, authorization policy, runtime configuration or live service was changed. The desktop-specific work skill named by AGENTS.md was not present in searched installed/repository skill locations; the bounded build fix used the repository guide and current code directly.

## Verification and limitations

Final unique Python outcomes across selected files: **792 passed, 2 failed**. Both remaining failures are the pre-existing autonomy CLI integration mismatch. Node regression tests: **2 passed**. Repeated tests are not counted twice.

| Check | Result |
|---|---|
| SessionDB | 342 passed |
| Packaging and project metadata | 22 passed |
| Non-stream stale timeout | 14 passed; validates existing local change, not a change authored in this audit |
| Autonomy runner | 24 passed, 2 failed (runner CLI registration); observed before audit edits |
| API server | 197 passed after allowing temporary loopback listeners |
| Bind guard, ACP approval isolation, cron jobs/profile isolation | 155 passed |
| Tool-definition cache isolation, Anthropic cache policy, background-review cache parity | 38 passed |
| New compiler/resolver regression tests | 2 passed |
| `node_modules/.bin/tsc -b apps/desktop` | Exit 0; renderer and referenced Electron project |
| Vite production renderer build | Exit 0; output in `/tmp/hermes-audit-desktop-dist`; size warning above |
| `git diff --check` | Passed |

The initial API run had 114 failures caused by sandbox refusal of aiohttp socket binding. A focused traceback established the environment cause, and the permitted rerun passed all 197 tests. Those initial failures are not classified as product defects. The first resolver fixture comparison also needed macOS realpath normalization; the final test handles `/var` versus `/private/var` correctly. An initial Vite CLI invocation used an unsupported `--root` flag; rerunning from the desktop directory completed successfully.

Commands were run through `scripts/run_tests.sh` (clean environment, per-file subprocesses, fixture-isolated HERMES_HOME) for the listed Python files. Node compiler/resolver tests use temporary source fixtures and do not launch a live backend. Supporting logs are in `evidence/`; the initial six-file run's storage/metadata/timeout/autonomy counts were captured in the task transcript, not a saved raw log. The TypeScript log is empty because the successful command emitted no diagnostics.

CI definitions were inspected, but remote CI history was not queried. Full Python suite, all desktop UI tests, native packaging/signing, Windows/Linux execution, paid provider calls, real messaging delivery, recovery drills and production load were not exercised. Default pytest excludes integration tests; a local green subset must not be described as complete end-to-end production validation. Local Node is v26.7.0; CI specifies Node 22, so remote CI remains a release requirement.

## Next decisions and approval boundary

1. Review the five-file build change (including its regression test) and this report. Resolve ownership of the pre-existing dirty work before staging or merging.
2. Run CI on the exact proposed commit, including the production build and new regression checks. Verify an installer or representative desktop launch before promoting it as a desktop release.
3. Separately complete autonomy CLI/profile routing if that dry-run workflow is still desired. Keep classifier outputs advisory; keyword classification does not authorize future execution.
4. For any approved deployment, capture running revision and a harmless functional completion receipt through the dedicated bridge, plus rollback instructions. A listening port or historical READY response is insufficient.

Unknown business evidence: adoption, retained use, reliability SLOs, provider spend, operator time saved, and maintenance burden relative to alternatives. NARROW rests on working shared architecture and concrete integration debt, not invented economics. Reconsider PIVOT/PARK only if measured operator value fails to justify ongoing reliability work.

Historical memory informed the capacity-accounting inspection: an August bridge repair counted active tasks rather than retained SSE queues. Current local code and tests were inspected independently; that older successful deployment/READY history is not asserted as current health.
