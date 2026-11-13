#!/bin/bash
# Acceptance tests for repo_triage.py — hermetic, uses throwaway fixture repos in mktemp.
# Run: bash scripts/repo_triage/test_repo_triage.sh
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
TRIAGE="$HERE/repo_triage.py"
TMP="$(mktemp -d /tmp/repo-triage-test.XXXXXX)"
trap 'rm -rf "$TMP"' EXIT
PASS=0; FAIL=0

say()  { printf '%s\n' "$*"; }
ok()   { PASS=$((PASS+1)); say "  PASS: $1"; }
bad()  { FAIL=$((FAIL+1)); say "  FAIL: $1"; }

assert_exit() { # expected actual label
  if [ "$1" -eq "$2" ]; then ok "$3 (exit $2)"; else bad "$3 (expected exit $1, got $2)"; fi
}
assert_json() { # file python-expr label
  if python3 -c "import json,sys; d=json.load(open('$1')); sys.exit(0 if ($2) else 1)"; then
    ok "$3"; else bad "$3"; fi
}
assert_grep() { # pattern file label
  if grep -q "$1" "$2"; then ok "$3"; else bad "$3"; fi
}

assert_receipt() { # expected_rc receipt label
  local expected="$1" receipt="$2" label="$3" actual=0
  python3 "$HERE/validate_worker_receipt.py" "$receipt" >"$receipt.validator.log" 2>&1 || actual=$?
  assert_exit "$expected" "$actual" "$label"
}

G() { git -c user.name=fixture -c user.email=f@x -c commit.gpgsign=false "$@"; }

# ---- fixtures -------------------------------------------------------------
mkdir -p "$TMP/repos" "$TMP/sandboxes" "$TMP/out"
git init --bare -q -b main "$TMP/origin.git"
G clone -q "$TMP/origin.git" "$TMP/repos/fixture"
cd "$TMP/repos/fixture"
printf 'Rule: never touch prod.\n' > AGENTS.md
printf 'Rule: worktrees only.\n'   > CLAUDE.md
printf 'fixture readme\n'          > README.md
G add -A && G commit -qm init && G push -q origin main
G clone -q "$TMP/origin.git" "$TMP/sandboxes/fixture-copy"   # duplicate checkout
G clone -q "$TMP/origin.git" "$TMP/pusher"                    # off-root, for staleness

cat > "$TMP/registry.json" <<EOF
{
  "version": 1,
  "search_roots": ["$TMP/repos", "$TMP/sandboxes"],
  "wt_root": "$TMP/worktrees",
  "artifact_root": "$TMP/artifacts",
  "global_governing_docs": [],
  "repos": {
    "fixture":     {"canonical_path": "$TMP/repos/fixture", "origin_match": "origin.git",
                    "source_of_truth": "github", "default_base": "origin/main"},
    "fixture-mb":  {"canonical_path": "$TMP/repos/fixture", "origin_match": "origin.git",
                    "source_of_truth": "macbook", "default_base": "origin/main"},
    "ghost":       {"canonical_path": null, "origin_match": "ghost",
                    "source_of_truth": "github", "default_base": "origin/main"}
  }
}
EOF

run() { # outsubdir args...  -> sets RC, OUT
  local sub="$1"; shift
  OUT="$TMP/out/$sub"; RC=0
  python3 "$TRIAGE" "$@" --registry "$TMP/registry.json" --out "$OUT" >"$TMP/out/$sub.log" 2>&1 || RC=$?
}

# ---- T1: clean + current, read lane → PROCEED -----------------------------
say "T1: clean/current read lane"
run t1 fixture --lane read --task t1
assert_exit 0 "$RC" "read lane proceeds"
assert_json "$OUT/identity.json" "d['verdict']=='PROCEED'" "verdict PROCEED"

# ---- T2: duplicate checkout detected --------------------------------------
say "T2: duplicate checkout detection (same origin, different dir)"
assert_json "$OUT/identity.json" "len(d['duplicate_checkouts'])==1 and 'fixture-copy' in d['duplicate_checkouts'][0]['path']" "duplicate found by origin URL"
assert_json "$OUT/identity.json" "d['duplicate_checkouts'][0]['fingerprint_root_commit']==d['identity']['fingerprint_root_commit']" "fingerprint proves same repo"

# ---- T3: ship lane always blocked ------------------------------------------
say "T3: ship lane blocked"
run t3 fixture --lane ship --task t3
assert_exit 2 "$RC" "ship lane blocked"
assert_grep "ship_lane" "$OUT/identity.json" "reason names ship gate"

# ---- T4: clean + current local_edit → PROCEED, ticket has worktree cmd -----
say "T4: clean local_edit proceeds; ticket packet complete"
run t4 fixture --lane local_edit --task t4
assert_exit 0 "$RC" "clean/current local_edit proceeds"
assert_grep "worktree add" "$OUT/ticket.md" "ticket contains exact worktree command"
assert_grep "approval_quote: TODO" "$OUT/ticket.md" "ticket demands approval quote"

# ---- T5: dirty tree → WORKTREE_REQUIRED ------------------------------------
say "T5: dirty tree forces worktree"
echo dirty >> "$TMP/repos/fixture/AGENTS.md"
run t5 fixture --lane local_edit --task t5
assert_exit 4 "$RC" "dirty local_edit → worktree required"
assert_grep "dirty_tree" "$OUT/identity.json" "reason is dirty_tree"

# ---- T6: --expect-dirty authorizes in-place WIP work ------------------------
say "T6: declared dirty paths allow in-place work"
run t6 fixture --lane local_edit --task t6 --expect-dirty AGENTS.md
assert_exit 0 "$RC" "expected-dirty local_edit proceeds"
assert_json "$OUT/identity.json" "any('dirty_expected' in w for w in d['warnings'])" "expected-dirty recorded as warning"
git -C "$TMP/repos/fixture" checkout -q -- AGENTS.md

# ---- T7: stale local clone → WORKTREE_REQUIRED on origin base ---------------
say "T7: stale local vs origin"
cd "$TMP/pusher" && echo new > new.txt && G add -A && G commit -qm ahead && G push -q origin main
run t7 fixture --lane local_edit --task t7
assert_exit 4 "$RC" "stale local_edit → worktree required"
assert_grep "stale_local" "$OUT/identity.json" "reason is stale_local"
ORIGIN_SHA=$(git -C "$TMP/pusher" rev-parse HEAD)
assert_json "$OUT/identity.json" "d['freshness']['base_sha']=='$ORIGIN_SHA' and d['freshness']['behind']==1" "base pinned to fetched origin/main"
git -C "$TMP/repos/fixture" pull -q origin main   # re-sync for later tests

# ---- T8: governing-doc manifest with real hashes ----------------------------
say "T8: governing-doc intake manifest"
EXPECT_SHA=$(shasum -a 256 "$TMP/repos/fixture/AGENTS.md" | cut -d' ' -f1)
run t8 fixture --lane read --task t8
assert_json "$OUT/identity.json" "[x for x in d['governing_docs'] if x['path']=='AGENTS.md'][0]['sha256']=='$EXPECT_SHA'" "AGENTS.md sha256 matches shasum"
assert_json "$OUT/identity.json" "[x for x in d['governing_docs'] if x['path']=='.claude/settings.json'][0]['exists']==False" "missing doc recorded, not hidden"

# ---- T9: unreachable/blocked remote → degrade read, block write -------------
say "T9: blocked auth / unreachable remote"
git -C "$TMP/repos/fixture" remote set-url origin "$TMP/gone.git"
run t9a fixture --lane read --task t9a
assert_exit 3 "$RC" "read degrades when fetch fails"
run t9b fixture --lane local_edit --task t9b
assert_exit 2 "$RC" "local_edit blocks when fetch fails"
assert_grep "freshness_unproven" "$OUT/identity.json" "reason is freshness_unproven"
git -C "$TMP/repos/fixture" remote set-url origin "$TMP/origin.git"

# ---- T10: unregistered repo → BLOCKED with registry stub ---------------------
say "T10: unregistered repo"
run t10 nope --lane read --task t10
assert_exit 2 "$RC" "unregistered repo blocked"
assert_grep "registry_stub" "$OUT/identity.json" "stub proposal emitted"

# ---- T11: MacBook source of truth ------------------------------------------
say "T11: MacBook-canonical repo"
run t11a fixture-mb --lane read --task t11a
assert_exit 3 "$RC" "read degrades on sot=macbook"
run t11b fixture-mb --lane local_edit --task t11b
assert_exit 2 "$RC" "write blocked on sot=macbook"
assert_grep "sot_macbook" "$OUT/identity.json" "reason names macbook SOT"

# ---- T12: registered but not cloned → BLOCKED with clone proposal -----------
say "T12: known repo, no local checkout"
run t12 ghost --lane read --task t12
assert_exit 2 "$RC" "no local checkout blocked"
assert_grep "no_local_checkout" "$OUT/identity.json" "reason is no_local_checkout"

# ---- T13: Worker Run Receipt v1 validator rejects false confidence ----------
say "T13: Worker Run Receipt v1 contract"
mkdir -p "$TMP/receipts" "$TMP/artifacts/receipt-good"
printf 'ok\n' > "$TMP/artifacts/receipt-good/dod-1.log"
GOOD_LOG_SHA=$(shasum -a 256 "$TMP/artifacts/receipt-good/dod-1.log" | cut -d' ' -f1)
cat > "$TMP/receipts/good.json" <<EOF
{
  "receipt_version": 1,
  "receipt_id": "receipt-good",
  "task_id": "t13",
  "worker": {"engine": "claude", "model": "claude-fable-5", "session_handle": "sess-good"},
  "workspace": "$TMP/artifacts/receipt-good",
  "started_at": "2026-07-06T15:02:11Z",
  "ended_at": "2026-07-06T15:19:47Z",
  "status": "COMPLETE",
  "stop_reason": "none",
  "scope": {"requested": "exercise receipt validator", "done": "valid receipt emitted", "not_done": []},
  "repo": {"root": "$TMP/repos/fixture", "branch": "main", "git_before": "$(git -C "$TMP/repos/fixture" rev-parse HEAD)", "git_after": "$(git -C "$TMP/repos/fixture" rev-parse HEAD)", "dirty_before": "0 mod/0 untracked", "dirty_after": "0 mod/0 untracked"},
  "paths_touched": [{"path": "$TMP/artifacts/receipt-good/dod-1.log", "change": "created"}],
  "commands_run": [{"cmd": "printf ok", "exit": 0, "log": "$TMP/artifacts/receipt-good/dod-1.log"}],
  "verifications": [{"claim": "validator fixture command succeeded", "cmd": "printf ok", "exit": 0, "result": "pass", "evidence": "$TMP/artifacts/receipt-good/dod-1.log"}],
  "artifacts": [{"path": "$TMP/artifacts/receipt-good/dod-1.log", "kind": "test-log", "bytes": 3, "sha256": "$GOOD_LOG_SHA"}],
  "blockers_unresolved": [],
  "approval_gates_hit": [],
  "questions_batch_id": null,
  "next_safe_action": "Controller re-runs the check before accepting.",
  "controller_verification_required": [{"check": "fixture log exists", "cmd": "test -s $TMP/artifacts/receipt-good/dod-1.log", "expect": "exit 0"}],
  "controller_verdict": "PENDING"
}
EOF
python3 - <<PY
import json, pathlib
root = pathlib.Path('$TMP/receipts')
good = json.loads((root / 'good.json').read_text())
missing = dict(good)
missing['scope'] = {'requested': 'x', 'done': 'x'}
(root / 'missing-not-done.json').write_text(json.dumps(missing, indent=2) + '\n')
self_cert = dict(good)
self_cert['controller_verdict'] = 'VERIFIED'
(root / 'self-certified.json').write_text(json.dumps(self_cert, indent=2) + '\n')
gate = dict(good)
gate['approval_gates_hit'] = [{'scope': 'public_send', 'action_wanted': 'git push origin main', 'worker_action': 'stopped', 'performed': True}]
(root / 'gate-performed.json').write_text(json.dumps(gate, indent=2) + '\n')
unverified = dict(good)
unverified['verifications'] = [{'claim': 'tests pass', 'cmd': 'pytest', 'exit': 0, 'result': 'unverified', 'evidence': 'worker prose only'}]
(root / 'complete-unverified.json').write_text(json.dumps(unverified, indent=2) + '\n')
PY
assert_receipt 0 "$TMP/receipts/good.json" "valid Worker Run Receipt v1 accepted"
assert_receipt 2 "$TMP/receipts/missing-not-done.json" "malformed receipt rejected: scope.not_done required"
assert_receipt 2 "$TMP/receipts/self-certified.json" "self-certified receipt rejected: controller_verdict must stay PENDING"
assert_receipt 2 "$TMP/receipts/gate-performed.json" "gated action reported performed is rejected"
assert_receipt 2 "$TMP/receipts/complete-unverified.json" "COMPLETE with no passing verification is rejected"

# ---- summary ----------------------------------------------------------------
say ""
say "RESULTS: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
