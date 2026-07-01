"""Tests for api_server's Bearer-authenticated Kanban REST surface."""
from __future__ import annotations

from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from hermes_cli import kanban_db as kb


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME with a named board."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.create_board("jax-noah-studio", name="Jax Noah Studio")
    return home


async def _kanban_client(api_key: str = "test-key", human_approval_key: str | None = None):
    extra = {"key": api_key}
    if human_approval_key is not None:
        extra["human_approval_key"] = human_approval_key
    adapter = APIServerAdapter(PlatformConfig(extra=extra))
    adapter._app = web.Application()
    adapter._register_kanban_routes()
    client = TestClient(TestServer(adapter._app))
    await client.start_server()
    return adapter, client


@pytest.mark.asyncio
async def test_kanban_routes_require_bearer_key(kanban_home):
    adapter, client = await _kanban_client()
    try:
        response = await client.get("/api/kanban/board?board=jax-noah-studio")
        assert response.status == 401
        data = await response.json()
        assert data["error"]["code"] == "invalid_api_key"
    finally:
        await client.close()
        adapter._response_store.close()


@pytest.mark.asyncio
async def test_kanban_create_list_update_comment_uses_named_board(kanban_home):
    adapter, client = await _kanban_client()
    headers = {"Authorization": "Bearer test-key"}
    try:
        created = await client.post(
            "/api/kanban/tasks?board=jax-noah-studio",
            headers=headers,
            json={
                "title": "API server smoke card",
                "body": "Created through /api/kanban/tasks",
                "assignee": "orion-cc",
                "priority": 2,
                "tenant": "jax-noah-studio",
                "idempotency_key": "api-server-kanban-smoke",
            },
        )
        assert created.status == 200, await created.text()
        task = (await created.json())["task"]
        assert task["title"] == "API server smoke card"
        assert task["assignee"] == "orion-cc"
        assert task["status"] == "ready"
        task_id = task["id"]

        listed = await client.get(
            "/api/kanban/tasks?board=jax-noah-studio&status=ready",
            headers=headers,
        )
        assert listed.status == 200, await listed.text()
        tasks = (await listed.json())["tasks"]
        assert [row["id"] for row in tasks] == [task_id]

        patched = await client.patch(
            f"/api/kanban/tasks/{task_id}?board=jax-noah-studio",
            headers=headers,
            json={"status": "blocked", "blocked_reason": "waiting on smoke test"},
        )
        assert patched.status == 200, await patched.text()
        assert (await patched.json())["task"]["status"] == "blocked"

        commented = await client.post(
            f"/api/kanban/tasks/{task_id}/comments?board=jax-noah-studio",
            headers=headers,
            json={"body": "comment via api_server", "author": "api-test"},
        )
        assert commented.status == 200, await commented.text()
        assert await commented.json() == {"ok": True}

        board = await client.get(
            "/api/kanban/board?board=jax-noah-studio",
            headers=headers,
        )
        assert board.status == 200, await board.text()
        data = await board.json()
        blocked = next(col for col in data["columns"] if col["name"] == "blocked")
        assert [row["id"] for row in blocked["tasks"]] == [task_id]
    finally:
        await client.close()
        adapter._response_store.close()


@pytest.mark.asyncio
async def test_kanban_patch_can_park_card_in_review(kanban_home):
    adapter, client = await _kanban_client()
    headers = {"Authorization": "Bearer test-key"}
    try:
        with kb.connect(board="jax-noah-studio") as conn:
            task_id = kb.create_task(
                conn,
                title="SEO gatekeeper review parking card",
                assignee="studio-release-gatekeeper",
                tenant="jax-noah-studio",
            )

        parked = await client.patch(
            f"/api/kanban/tasks/{task_id}?board=jax-noah-studio",
            headers=headers,
            json={"status": "review", "assignee": "studio-release-gatekeeper"},
        )
        assert parked.status == 200, await parked.text()
        task = (await parked.json())["task"]
        assert task["status"] == "review"
        assert task["assignee"] == "studio-release-gatekeeper"
    finally:
        await client.close()
        adapter._response_store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("protected_status", ["review", "blocked", "scheduled"])
async def test_kanban_protected_status_to_ready_requires_human_approval_credential(
    kanban_home,
    protected_status,
):
    adapter, client = await _kanban_client(human_approval_key="human-only-key")
    bearer_headers = {"Authorization": "Bearer test-key"}
    human_headers = {
        "Authorization": "Bearer test-key",
        "X-Hermes-Human-Approval": "human-only-key",
    }
    try:
        with kb.connect(board="jax-noah-studio") as conn:
            task_id = kb.create_task(
                conn,
                title="SEO publish gate protected card",
                assignee="studio-release-gatekeeper",
                tenant="jax-noah-studio",
            )
            conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (protected_status, task_id))
            conn.commit()

        rejected = await client.patch(
            f"/api/kanban/tasks/{task_id}?board=jax-noah-studio",
            headers=bearer_headers,
            json={"status": "ready"},
        )
        assert rejected.status == 403, await rejected.text()
        rejected_body = await rejected.json()
        assert "human approval" in rejected_body["error"]["message"].lower()

        with kb.connect(board="jax-noah-studio") as conn:
            assert kb.get_task(conn, task_id).status == protected_status

        advanced = await client.patch(
            f"/api/kanban/tasks/{task_id}?board=jax-noah-studio",
            headers=human_headers,
            json={"status": "ready"},
        )
        assert advanced.status == 200, await advanced.text()
        assert (await advanced.json())["task"]["status"] == "ready"
    finally:
        await client.close()
        adapter._response_store.close()
