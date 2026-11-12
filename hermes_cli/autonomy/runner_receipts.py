"""Receipt rendering for Autonomy Runner v1 dry-runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def chmod_private(path: Path) -> None:
    try:
        path.chmod(0o600)
    except OSError:
        pass


def write_private(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "wb" if isinstance(content, bytes) else "w"
    kwargs = {} if isinstance(content, bytes) else {"encoding": "utf-8"}
    with path.open(mode, **kwargs) as handle:
        handle.write(content)
    chmod_private(path)


def render_markdown(receipt: dict[str, Any]) -> str:
    selected = receipt.get("selected_task") or {}
    source_snapshot = receipt.get("source_snapshot") or {}
    kanban_source = receipt.get("kanban_source") or {}
    lines = [
        "# Autonomy Runner v1 Dry-Run Receipt",
        "",
        f"- Verdict: {receipt.get('verdict', 'DRY_RUN_ONLY')}",
        f"- Receipt type: {receipt.get('receipt_type')}",
        f"- Profile: {receipt.get('profile')}",
        f"- Action class: {receipt.get('action_class')}",
        f"- Research first required: {receipt.get('research_first_required')}",
        f"- Deep reasoning escalation: {receipt.get('deep_reasoning_escalation')}",
        f"- Source snapshot: {source_snapshot.get('path')}",
        f"- Kanban DB: {kanban_source.get('db_path')}",
        f"- Freshness: {kanban_source.get('freshness')}",
        "",
        "## Selected Task",
        "",
    ]
    if selected:
        lines.extend(
            [
                f"- ID: {selected.get('id')}",
                f"- Title: {selected.get('title')}",
                f"- Status: {selected.get('status')}",
                f"- Priority: {selected.get('priority')}",
            ]
        )
    else:
        lines.append("- None")
    candidates = ((receipt.get("selection") or {}).get("eligible_candidates") or [])
    lines.extend(["", "## Eligible Candidates", ""])
    if candidates:
        lines.append(f"Top listed: {len(candidates)} / candidate_count={((receipt.get('selection') or {}).get('candidate_count'))}")
        lines.append("")
        for candidate in candidates:
            lines.append(
                f"- #{candidate.get('rank')} `{candidate.get('id')}` — {candidate.get('title')} "
                f"/ action={candidate.get('action_class_preview')} "
                f"/ research_first={candidate.get('research_first_preview')} "
                f"/ deep={candidate.get('deep_reasoning_preview')}"
            )
    else:
        lines.append("- None listed")
    lines.extend(["", "## Classification Reasons", ""])
    for reason in receipt.get("classification_reasons") or []:
        lines.append(f"- {reason}")
    lines.extend(["", "## Research Plan", ""])
    for item in receipt.get("research_plan") or []:
        lines.append(f"- {item}")
    lines.extend(["", "## Proposed Plan", ""])
    for item in receipt.get("plan") or []:
        lines.append(f"- {item}")
    lines.extend(["", "## Verification Plan", ""])
    for item in receipt.get("tests") or []:
        lines.append(f"- {item}")
    lines.extend(["", "## Rollback Plan", ""])
    for item in receipt.get("rollback") or []:
        lines.append(f"- {item}")
    lines.extend(
        [
            "",
            "## Route",
            "",
            *[f"- {item}" for item in receipt.get("model_route") or []],
            "",
            "## Stop Conditions",
            "",
            *[f"- {item}" for item in receipt.get("stop_conditions") or []],
            "",
            "## Exact Nick Decision Needed",
            "",
            str(receipt.get("exact_nick_decision_needed") or "None."),
            "",
            "## Mutation Proof",
            "",
            f"- Mutations performed: {receipt.get('mutations_performed')}",
            f"- Dashboard actions invoked: {receipt.get('dashboard_actions_invoked')}",
            f"- DB writes: {receipt.get('db_writes')}",
            f"- Cron changes: {receipt.get('cron_changes')}",
            f"- Runtime changes: {receipt.get('runtime_changes')}",
            f"- Model calls performed: {receipt.get('model_calls_performed')}",
            "",
        ]
    )
    return "\n".join(lines)


def write_runner_receipts(receipt: dict[str, Any], output_dir: str | Path) -> dict[str, str]:
    out = Path(output_dir).expanduser().resolve()
    json_path = out / "autonomy-runner-dry-run.json"
    markdown_path = out / "autonomy-runner-dry-run.md"
    write_private(json_path, json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    write_private(markdown_path, render_markdown(receipt))
    return {"json": str(json_path), "markdown": str(markdown_path)}


def render_candidates_markdown(payload: dict[str, Any]) -> str:
    lines = [
        "# Autonomy Runner Candidates",
        "",
        f"- Profile: {payload.get('profile')}",
        f"- Generated: {payload.get('generated_at')}",
        f"- OK: {payload.get('ok')}",
        f"- Candidate count: {payload.get('candidate_count', 0)}",
        "",
    ]
    candidates = payload.get("eligible_candidates") or []
    if candidates:
        lines += [
            "| Rank | ID | Title | Action class | Research first | Deep reasoning | Gating |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for item in candidates:
            cells = [
                item.get("rank"),
                item.get("id"),
                item.get("title"),
                item.get("action_class_preview"),
                item.get("research_first_preview"),
                item.get("deep_reasoning_preview"),
                item.get("gating_reason"),
            ]
            lines.append("| " + " | ".join(str(c).replace("|", "\\|") for c in cells) + " |")
    else:
        lines.append("No eligible candidates.")
    reasons = payload.get("reasons") or []
    if reasons:
        lines += ["", "## Reasons", ""] + [f"- {reason}" for reason in reasons]
    return "\n".join(lines) + "\n"


def write_candidate_list(payload: dict[str, Any], output_dir: str | Path) -> dict[str, str]:
    out = Path(output_dir).expanduser().resolve()
    json_path = out / "autonomy-runner-candidates.json"
    markdown_path = out / "autonomy-runner-candidates.md"
    write_private(json_path, json.dumps(payload, indent=2, sort_keys=True) + "\n")
    write_private(markdown_path, render_candidates_markdown(payload))
    return {"json": str(json_path), "markdown": str(markdown_path)}
