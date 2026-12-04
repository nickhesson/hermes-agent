#!/usr/bin/env python3
"""repo_triage.py — pre-dispatch repo identity/freshness/dirty-state proofs for Hermes workers.

Part of the Repo/WIP Triage Harness (docs/autonomy/repo-triage-harness.md).

Read-only by design: the only mutations this tool performs are
  (a) `git fetch origin` updating remote-tracking refs (disable with --offline), and
  (b) artifact writes under the output directory.
It never checks out, resets, stashes, cleans, pushes, or creates worktrees —
it PROVES state and emits the exact commands for the controller to run.

Exit codes (controller contract):
  0  PROCEED             in-place work acceptable for this lane
  2  BLOCKED             do not dispatch; reason in output + identity.json
  3  DEGRADED_READ_ONLY  only read-lane work may proceed; flags recorded
  4  WORKTREE_REQUIRED   dispatch allowed ONLY into the fresh worktree whose
                         exact creation command is in ticket.md
  1  reserved for tool crashes (never a policy verdict)
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

VERSION = "0.1.0"

PROCEED = "PROCEED"
BLOCKED = "BLOCKED"
DEGRADED = "DEGRADED_READ_ONLY"
WORKTREE = "WORKTREE_REQUIRED"
EXIT_CODE = {PROCEED: 0, BLOCKED: 2, DEGRADED: 3, WORKTREE: 4}
SEVERITY = {PROCEED: 0, WORKTREE: 1, DEGRADED: 2, BLOCKED: 3}

LANES = ("read", "propose", "local_edit", "ship")
# Alignment with docs/autonomy/approval-matrix.md action classes.
LANE_ACTION_CLASS = {
    "read": "read_only",
    "propose": "local_draft",
    "local_edit": "local_code_patch",
    "ship": "push_pr_merge_deploy (APPROVAL_CARD/ASK_NICK — never autonomous)",
}

DEFAULT_GOVERNING_DOCS = ["AGENTS.md", "CLAUDE.md", "README.md", ".claude/settings.json"]
DEFAULT_FORBIDDEN = [
    "git push / PR create / merge / tag / release / deploy (ship gate: Nick approval card only)",
    "switching branches in, or otherwise mutating, the canonical checkout (side worktree only)",
    "git reset / stash / clean / checkout -- in any tree the worker did not create",
    "editing paths outside the assigned worktree; touching profiles/, .env, tokens, secrets",
    "installing global dependencies or changing machine/runtime config",
    "certifying own work as done (independent reviewer runs DoD)",
]


def git_env():
    env = dict(os.environ)
    env.update({
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/usr/bin/false",
        "GIT_SSH_COMMAND": "ssh -oBatchMode=yes -oConnectTimeout=8",
        "LC_ALL": "C",
    })
    return env


def git(repo, *args, timeout=30, strip=True):
    try:
        p = subprocess.run(["git", "-C", str(repo), *args],
                           capture_output=True, text=True, timeout=timeout, env=git_env())
        # strip=False preserves leading whitespace, which is significant in porcelain output
        return p.returncode, p.stdout.strip() if strip else p.stdout, p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except FileNotFoundError:
        return 127, "", "git not found"


def classify_git_error(rc, err):
    e = err.lower()
    if rc == 124:
        return "timeout"
    if any(s in e for s in ("terminal prompts disabled", "could not read username",
                            "permission denied", "publickey", "authentication failed",
                            "invalid credentials", "403")):
        return "auth"
    if any(s in e for s in ("could not resolve host", "unable to access", "connection",
                            "network is unreachable", "operation timed out")):
        return "network"
    if any(s in e for s in ("does not appear to be a git repository", "no such file",
                            "repository not found")):
        return "missing_remote"
    return "other"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def repo_fingerprint(repo):
    """Root-commit SHA: identifies a repo across renames/duplicate clones."""
    rc, out, _ = git(repo, "rev-list", "--max-parents=0", "HEAD")
    return out.splitlines()[0] if rc == 0 and out else None


def identity_proof(repo):
    ident = {}
    rc, out, _ = git(repo, "rev-parse", "--show-toplevel")
    ident["toplevel"] = out if rc == 0 else None
    rc, out, _ = git(repo, "rev-parse", "HEAD")
    ident["head_sha"] = out if rc == 0 else None
    rc, out, _ = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    ident["branch"] = out if rc == 0 else None
    rc, out, _ = git(repo, "config", "--get", "remote.origin.url")
    ident["origin_url"] = out if rc == 0 and out else None
    rc, gd, _ = git(repo, "rev-parse", "--git-dir")
    rc2, gcd, _ = git(repo, "rev-parse", "--git-common-dir")
    ident["is_linked_worktree"] = (rc == 0 and rc2 == 0 and gd != gcd)
    ident["fingerprint_root_commit"] = repo_fingerprint(repo)
    return ident


def worktree_inventory(repo):
    rc, out, _ = git(repo, "worktree", "list", "--porcelain")
    if rc != 0:
        return {"linked": [], "prunable": []}
    entries, cur = [], {}
    for line in out.splitlines() + [""]:
        if not line.strip():
            if cur:
                entries.append(cur)
                cur = {}
            continue
        key, _, val = line.partition(" ")
        cur[key] = val or True
    main_path = entries[0]["worktree"] if entries else None
    linked = [e for e in entries if e.get("worktree") != main_path]
    return {
        "linked": [{"path": e.get("worktree"), "head": (e.get("HEAD") or "")[:9],
                    "branch": e.get("branch"), "prunable": bool(e.get("prunable"))}
                   for e in linked],
        "prunable": [e.get("worktree") for e in linked if e.get("prunable")],
    }


def dirty_state(repo):
    rc, out, _ = git(repo, "status", "--porcelain", strip=False)
    staged = unstaged = untracked = conflicted = 0
    paths = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        xy, path = line[:2], line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        paths.append(path.strip().strip('"'))
        if xy == "??":
            untracked += 1
        elif "U" in xy or xy in ("AA", "DD"):
            conflicted += 1
        else:
            if xy[0] != " ":
                staged += 1
            if xy[1] != " ":
                unstaged += 1
    rc, out, _ = git(repo, "stash", "list")
    stashes = len(out.splitlines()) if rc == 0 and out else 0
    return {"staged": staged, "unstaged": unstaged, "untracked": untracked,
            "conflicted": conflicted, "stash_count": stashes,
            "total": staged + unstaged + untracked + conflicted, "paths": paths}


def freshness_proof(repo, entry, offline):
    info = {"has_remote": False, "fetched": False, "fetch_error": None,
            "fetch_error_class": None, "offline": offline,
            "base_ref": None, "base_sha": None, "ahead": None, "behind": None}
    rc, url, _ = git(repo, "config", "--get", "remote.origin.url")
    info["has_remote"] = bool(rc == 0 and url)
    if info["has_remote"] and not offline:
        rc, _, err = git(repo, "fetch", "--quiet", "origin", timeout=25)
        if rc == 0:
            info["fetched"] = True
        else:
            info["fetch_error"] = err[:400]
            info["fetch_error_class"] = classify_git_error(rc, err)
    for ref in [entry.get("default_base"), "origin/main", "origin/master", "main", "master", "HEAD"]:
        if not ref:
            continue
        rc, sha, _ = git(repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
        if rc == 0 and sha:
            info["base_ref"], info["base_sha"] = ref, sha
            break
    if info["base_ref"]:
        rc, out, _ = git(repo, "rev-list", "--left-right", "--count",
                         f"{info['base_ref']}...HEAD")
        if rc == 0 and out:
            behind, ahead = (int(x) for x in out.split())
            info["behind"], info["ahead"] = behind, ahead
    return info


def governing_docs_manifest(repo, entry, registry):
    docs = []
    for rel in entry.get("governing_docs", DEFAULT_GOVERNING_DOCS):
        p = Path(repo) / rel
        d = {"path": rel, "exists": p.is_file()}
        if d["exists"]:
            d["sha256"] = sha256_file(p)
            d["bytes"] = p.stat().st_size
        docs.append(d)
    for abspath in registry.get("global_governing_docs", []):
        p = Path(os.path.expanduser(abspath))
        d = {"path": str(p), "exists": p.is_file(), "scope": "global"}
        if d["exists"]:
            d["sha256"] = sha256_file(p)
            d["bytes"] = p.stat().st_size
        docs.append(d)
    return docs


def scan_duplicates(registry, entry, canonical):
    matcher = (entry.get("origin_match") or "").lower()
    canonical_resolved = Path(canonical).resolve() if canonical else None
    dups = []
    if not matcher:
        return dups
    for root in registry.get("search_roots", []):
        root = Path(os.path.expanduser(root))
        if not root.is_dir():
            continue
        candidates = []
        try:
            for child in root.iterdir():
                if not child.is_dir():
                    continue
                if (child / ".git").exists():
                    candidates.append(child)
                else:
                    try:
                        for sub in child.iterdir():
                            if sub.is_dir() and (sub / ".git").exists():
                                candidates.append(sub)
                    except PermissionError:
                        pass
        except PermissionError:
            continue
        for cand in candidates:
            if canonical_resolved and cand.resolve() == canonical_resolved:
                continue
            rc, url, _ = git(cand, "config", "--get", "remote.origin.url")
            if rc != 0 or matcher not in url.lower():
                continue
            rc, head, _ = git(cand, "rev-parse", "--short", "HEAD")
            rc2, branch, _ = git(cand, "rev-parse", "--abbrev-ref", "HEAD")
            dups.append({"path": str(cand), "origin_url": url,
                         "head": head if rc == 0 else None,
                         "branch": branch if rc2 == 0 else None,
                         "fingerprint_root_commit": repo_fingerprint(cand)})
    return dups


def evaluate(lane, entry, dirty, fresh, dups, docs, wt_inv, ident, expect_dirty):
    verdict = PROCEED
    reasons, warnings = [], []

    def worse(v, reason):
        nonlocal verdict
        reasons.append(f"[{v}] {reason}")
        if SEVERITY[v] > SEVERITY[verdict]:
            verdict = v

    if lane == "ship":
        worse(BLOCKED, "ship_lane: push/PR/merge/deploy is never autonomous. "
                       "Prepare artifacts + approval card; execute only on Nick's per-instance approval.")

    sot = entry.get("source_of_truth", "github")
    if sot == "macbook":
        probe = ("ssh <macbook-tailscale-host> git -C <macbook-path> "
                 "'rev-parse HEAD && status --porcelain'")
        if lane in ("read", "propose"):
            worse(DEGRADED, f"sot_macbook: MacBook holds source of truth; this local view is "
                            f"unproven. Probe before trusting: {probe}")
        elif lane == "local_edit":
            worse(BLOCKED, "sot_macbook_write: never write-dispatch against a secondary copy of a "
                           "MacBook-canonical repo. Sync/pull from MacBook first or move SOT.")

    if fresh["has_remote"] and not fresh["offline"] and not fresh["fetched"]:
        cls = fresh["fetch_error_class"]
        if lane in ("read", "propose"):
            worse(DEGRADED, f"freshness_unproven ({cls}): fetch failed; remote-tracking refs are "
                            f"stale-of-unknown-age. Read-only OK with this flag recorded.")
        elif lane == "local_edit":
            worse(BLOCKED, f"freshness_unproven_write ({cls}): will not write-dispatch when the "
                           f"source of truth cannot be reached. Fix {cls} first (do NOT retry >2x).")

    if not fresh["has_remote"]:
        warnings.append("no_remote: repo has no origin — this checkout IS the only copy "
                        "(source of truth = this disk). Backup exposure; consider adding a remote.")
    if fresh["offline"]:
        warnings.append("freshness_skipped_offline: --offline given; behind/ahead reflect the "
                        "last fetch, not current remote state.")

    unexpected = dirty["paths"]
    if expect_dirty:
        norm = [p.rstrip("/") for p in expect_dirty]
        unexpected = [p for p in dirty["paths"]
                      if not any(p == e or p.startswith(e + "/") or p.startswith(e) for e in norm)]
    if dirty["total"] > 0 and unexpected:
        msg = (f"dirty_tree: {dirty['total']} dirty path(s), {len(unexpected)} not declared in "
               f"--expect-dirty (e.g. {unexpected[:3]}). Never dispatch a write worker into an "
               f"unexpected-dirty tree; use the side worktree command in ticket.md.")
        if lane in ("propose", "local_edit"):
            worse(WORKTREE, msg)
        else:
            warnings.append("dirty_tree_read_ok: " + msg)
    elif dirty["total"] > 0:
        warnings.append(f"dirty_expected: all {dirty['total']} dirty paths matched --expect-dirty; "
                        f"in-place work on this WIP is authorized by the ticket.")

    if fresh.get("behind"):
        msg = (f"stale_local: HEAD is behind {fresh['base_ref']} by {fresh['behind']} commit(s). "
               f"Base new work on {fresh['base_ref']} ({(fresh['base_sha'] or '')[:9]}), not local HEAD.")
        if lane in ("propose", "local_edit"):
            worse(WORKTREE, msg)
        else:
            warnings.append("stale_view: " + msg)

    if fresh.get("ahead") and sot == "github":
        warnings.append(f"local_ahead_of_sot: {fresh['ahead']} local commit(s) not on "
                        f"{fresh['base_ref']} — unpushed WIP exists; do not assume GitHub has it.")

    if dups:
        warnings.append("duplicate_checkouts: same origin at "
                        + ", ".join(d["path"] for d in dups)
                        + " — registry canonical wins; do not work in shadows.")
    if wt_inv["prunable"]:
        warnings.append(f"prunable_worktrees: {wt_inv['prunable']} (deleted on disk; "
                        f"`git worktree prune` is a controller decision, not the worker's).")
    if ident.get("branch") == "HEAD":
        warnings.append("detached_head: canonical checkout is on a detached HEAD.")
    repo_local = [d for d in docs if d.get("scope") != "global"]
    if not any(d["exists"] and d["path"] in ("AGENTS.md", "CLAUDE.md") for d in repo_local):
        warnings.append("no_repo_agent_contract: neither AGENTS.md nor CLAUDE.md exists in this "
                        "repo — governing rules come only from global docs.")
    if dirty["stash_count"]:
        warnings.append(f"stashes_present: {dirty['stash_count']} stash(es) — possible lost WIP.")

    return verdict, reasons, warnings


def blocked_result(args, reason, extra=None):
    return {
        "tool": "repo_triage", "version": VERSION,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repo_key": args.repo, "lane": args.lane, "task": args.task,
        "verdict": BLOCKED, "reasons": [f"[{BLOCKED}] {reason}"], "warnings": [],
        **(extra or {}),
    }


def write_artifacts(out_dir, result, ticket_md):
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "identity.json").write_text(json.dumps(result, indent=2) + "\n")
    (out_dir / "ticket.md").write_text(ticket_md)
    return out_dir / "identity.json", out_dir / "ticket.md"


def render_ticket(result, entry, registry, wt_cmd):
    r = result
    docs_lines = "\n".join(
        f"  - path: {d['path']}\n    exists: {d['exists']}"
        + (f"\n    sha256: {d['sha256']}" if d.get("sha256") else "")
        for d in r.get("governing_docs", []))
    forbidden = "\n".join(f"  - {f}" for f in DEFAULT_FORBIDDEN)
    reasons = "\n".join(f"  - {x}" for x in r["reasons"]) or "  - none"
    warnings = "\n".join(f"  - {x}" for x in r["warnings"]) or "  - none"
    dirty = r.get("dirty", {})
    fresh = r.get("freshness", {})
    dups = r.get("duplicate_checkouts", [])
    return f"""# Worker Ticket Packet — {r['ticket_id']}

> Generated by repo_triage v{VERSION} at {r['generated_utc']}. Proofs are stale after ~10 min;
> re-run triage if dispatch is delayed. Controller fills every TODO before dispatch.

```yaml
ticket_id: {r['ticket_id']}
created_utc: {r['generated_utc']}
lane: {r['lane']}                      # read | propose | local_edit | ship
action_class: {LANE_ACTION_CLASS[r['lane']]}
verdict: {r['verdict']}

# --- identity proof ---
repo_key: {r['repo_key']}
canonical_path: {r.get('canonical_path')}
origin_url: {r.get('identity', {}).get('origin_url')}
source_of_truth: {entry.get('source_of_truth', 'github')}
repo_fingerprint_root_commit: {r.get('identity', {}).get('fingerprint_root_commit')}
observed_head_sha: {r.get('identity', {}).get('head_sha')}
observed_branch: {r.get('identity', {}).get('branch')}

# --- freshness proof ---
fetched: {fresh.get('fetched')}
base_ref: {fresh.get('base_ref')}
base_sha: {fresh.get('base_sha')}
behind_base: {fresh.get('behind')}
ahead_of_base: {fresh.get('ahead')}

# --- dirty-state proof ---
dirty_total: {dirty.get('total')}
dirty_breakdown: staged={dirty.get('staged')} unstaged={dirty.get('unstaged')} untracked={dirty.get('untracked')} conflicted={dirty.get('conflicted')} stashes={dirty.get('stash_count')}
expect_dirty_declared: {r.get('expect_dirty') or []}

# --- duplicates / worktrees ---
duplicate_checkouts: {[d['path'] for d in dups]}
linked_worktrees: {len(r.get('worktrees', {}).get('linked', []))}

# --- governing-doc intake (worker must quote one binding constraint per existing doc) ---
governing_docs:
{docs_lines}

# --- workspace (controller runs this; worker never creates its own) ---
workspace_branch: agent/{r['ticket_id']}
worktree_cmd: |
  {wt_cmd}

# --- controller-filled before dispatch ---
task_statement: TODO(one paragraph, includes why + done-looks-like)
allowed_actions: TODO(explicit list; anything absent is forbidden)
approval_scope: TODO(none | local_files:<paths> | see approval-matrix.md)
approval_quote: TODO(verbatim Nick approval if lane=local_edit touches gated scope, else "n/a")
dod_commands: TODO(machine-checkable, run by reviewer not author)
artifact_dir: {r.get('artifact_dir')}
timebox_minutes: 45
retry_budget: 2
reviewer: TODO(different session/engine than author)

forbidden_actions:
{forbidden}
```

## Triage verdict: {r['verdict']}

Reasons:
{reasons}

Warnings:
{warnings}
"""


def main():
    ap = argparse.ArgumentParser(description="Pre-dispatch repo triage proofs")
    ap.add_argument("repo", help="repo key in the registry")
    ap.add_argument("--lane", required=True, choices=LANES)
    ap.add_argument("--task", default="untitled", help="short task slug for ticket id")
    ap.add_argument("--offline", action="store_true", help="skip git fetch")
    ap.add_argument("--expect-dirty", action="append", default=[],
                    help="path prefix expected dirty (repeatable); authorizes in-place WIP work")
    ap.add_argument("--registry", default=str(Path(__file__).parent / "repo_registry.json"))
    ap.add_argument("--out", default=None, help="artifact dir (default: artifact_root/<ticket_id>)")
    args = ap.parse_args()

    try:
        registry = json.loads(Path(args.registry).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"FATAL: cannot read registry {args.registry}: {e}", file=sys.stderr)
        return 1

    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    slug = "".join(c if c.isalnum() or c == "-" else "-" for c in args.task.lower())[:40]
    ticket_id = f"rt-{ts}-{slug}-{uuid.uuid4().hex[:6]}"
    artifact_root = os.path.expanduser(
        registry.get("artifact_root", "~/HermesCommandCenter/workspaces/repo-triage"))
    out_dir = Path(args.out) if args.out else Path(artifact_root) / ticket_id
    wt_root = os.path.expanduser(registry.get("wt_root", "~/HermesProjects/worktrees"))

    entry = registry.get("repos", {}).get(args.repo)
    if entry is None:
        stub = {args.repo: {"canonical_path": "TODO", "origin_match": "TODO",
                            "source_of_truth": "github", "default_base": "origin/main",
                            "governing_docs": DEFAULT_GOVERNING_DOCS, "notes": ""}}
        result = blocked_result(args, f"unregistered_repo: '{args.repo}' not in registry. "
                                      f"Ask Nick once for canonical path + source of truth, then add:",
                                {"registry_stub": stub, "ticket_id": ticket_id})
        result["artifact_dir"] = str(out_dir)
        ipath, tpath = write_artifacts(out_dir, result, render_ticket(result, {}, registry, "n/a"))
        print(f"VERDICT: {BLOCKED} (unregistered repo)\nRegistry stub proposal:\n"
              + json.dumps(stub, indent=2) + f"\nArtifacts: {ipath}")
        return EXIT_CODE[BLOCKED]

    canonical = entry.get("canonical_path")
    if not canonical:
        result = blocked_result(
            args, f"no_local_checkout: registry has no canonical path for '{args.repo}'. "
                  f"Propose: git clone <origin> ~/HermesProjects/repos/{args.repo} "
                  f"(clone needs no approval; registering it does — one line to Nick).",
            {"ticket_id": ticket_id, "registry_entry": entry})
        result["artifact_dir"] = str(out_dir)
        ipath, _ = write_artifacts(out_dir, result, render_ticket(result, entry, registry, "n/a"))
        print(f"VERDICT: {BLOCKED} (no local checkout)\nArtifacts: {ipath}")
        return EXIT_CODE[BLOCKED]

    canonical = Path(os.path.expanduser(canonical))
    rc, _, _ = git(canonical, "rev-parse", "--git-dir")
    if not canonical.is_dir() or rc != 0:
        result = blocked_result(args, f"bad_canonical: {canonical} is missing or not a git repo. "
                                      f"Fix the registry or restore the checkout.",
                                {"ticket_id": ticket_id})
        result["artifact_dir"] = str(out_dir)
        ipath, _ = write_artifacts(out_dir, result, render_ticket(result, entry, registry, "n/a"))
        print(f"VERDICT: {BLOCKED} (bad canonical path)\nArtifacts: {ipath}")
        return EXIT_CODE[BLOCKED]

    ident = identity_proof(canonical)
    dirty = dirty_state(canonical)
    fresh = freshness_proof(canonical, entry, args.offline)
    docs = governing_docs_manifest(canonical, entry, registry)
    dups = scan_duplicates(registry, entry, canonical)
    wt_inv = worktree_inventory(canonical)

    verdict, reasons, warnings = evaluate(
        args.lane, entry, dirty, fresh, dups, docs, wt_inv, ident, args.expect_dirty)

    base_for_wt = fresh.get("base_sha") or ident.get("head_sha") or "HEAD"
    wt_cmd = (f"git -C {canonical} worktree add {wt_root}/{ticket_id} "
              f"-b agent/{ticket_id} {base_for_wt}")

    result = {
        "tool": "repo_triage", "version": VERSION,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ticket_id": ticket_id, "repo_key": args.repo, "lane": args.lane,
        "task": args.task, "verdict": verdict, "reasons": reasons, "warnings": warnings,
        "canonical_path": str(canonical), "identity": ident, "dirty": dirty,
        "freshness": fresh, "governing_docs": docs, "duplicate_checkouts": dups,
        "worktrees": wt_inv, "expect_dirty": args.expect_dirty,
        "worktree_cmd": wt_cmd, "artifact_dir": str(out_dir),
    }
    ipath, tpath = write_artifacts(out_dir, result, render_ticket(result, entry, registry, wt_cmd))

    print(f"VERDICT: {verdict} (exit {EXIT_CODE[verdict]})")
    for x in reasons:
        print(f"  reason: {x}")
    for x in warnings:
        print(f"  warn:   {x}")
    print(f"Artifacts: {ipath}\n           {tpath}")
    if verdict == WORKTREE:
        print(f"Next: {wt_cmd}")
    return EXIT_CODE[verdict]


if __name__ == "__main__":
    sys.exit(main())
