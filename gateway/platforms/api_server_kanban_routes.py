"""Local Kanban compatibility routes, preserving the separate human gate.

Ported from the canonical Nick-Core API adapter; SQLite calls remain off the
API event loop. Registered only at native /api/kanban, not profile mirrors.
"""
import asyncio
import hmac
import logging
from typing import Optional
from aiohttp import web

logger = logging.getLogger(__name__)


def _coerce_request_bool(value, *, default=False):
    from gateway.platforms.api_server import _coerce_request_bool as coerce
    return coerce(value, default=default)


def _openai_error(message):
    return {"error": {"message": message}}


class KanbanRoutesMixin:
    def _register_kanban_routes(self) -> None:
        """Register Bearer-authenticated Kanban control-plane routes."""
        if self._app is None:
            raise RuntimeError("API server app is not initialized")
        self._app.router.add_get("/api/kanban/boards", self._handle_kanban_boards)
        self._app.router.add_get("/api/kanban/board", self._handle_kanban_board)
        self._app.router.add_get("/api/kanban/stats", self._handle_kanban_stats)
        self._app.router.add_get("/api/kanban/assignees", self._handle_kanban_assignees)
        self._app.router.add_get("/api/kanban/tasks", self._handle_kanban_tasks)
        self._app.router.add_post("/api/kanban/tasks", self._handle_kanban_create_task)
        self._app.router.add_patch("/api/kanban/tasks/{task_id}", self._handle_kanban_patch_task)
        self._app.router.add_post("/api/kanban/tasks/{task_id}/comments", self._handle_kanban_add_comment)
        self._app.router.add_post("/api/kanban/dispatch", self._handle_kanban_dispatch)

    @staticmethod
    async def _request_json_dict(request: "web.Request") -> tuple[Optional[dict], Optional["web.Response"]]:
        try:
            body = await request.json()
        except Exception:
            return None, web.json_response(_openai_error("Invalid JSON"), status=400)
        if not isinstance(body, dict):
            return None, web.json_response(_openai_error("JSON body must be an object"), status=400)
        return body, None

    @staticmethod
    def _http_exception_response(exc: Exception) -> "web.Response":
        status = int(getattr(exc, "status_code", 500) or 500)
        detail = getattr(exc, "detail", None)
        if isinstance(detail, (dict, list)):
            payload = {"error": detail}
        else:
            payload = {"error": {"message": str(detail or exc)}}
        return web.json_response(payload, status=status)

    def _check_kanban_auth(self, request: "web.Request") -> Optional["web.Response"]:
        # Same Bearer API_SERVER_KEY path as the rest of api_server. The
        # dashboard plugin's cookie/session auth stays separate and untouched.
        return self._check_auth(request)

    def _kanban_human_approved(self, request: "web.Request") -> bool:
        """True only when the caller supplies the separate human gate token."""
        if not self._human_approval_key:
            return False
        supplied = request.headers.get("X-Hermes-Human-Approval", "").strip()
        return bool(supplied) and hmac.compare_digest(supplied, self._human_approval_key)

    # NOTE (2026-07-01 incident): every kanban handler runs its sqlite work
    # via asyncio.to_thread — plugin_api/kanban_db are synchronous with a
    # busy_timeout of up to 120s, and running them on the event loop stalls
    # ALL of api_server (and the gateway heartbeats) whenever the kanban DB
    # is contended.  Do not call kapi/kanban_db directly from a handler.

    async def _handle_kanban_boards(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_kanban_auth(request)
        if auth_err is not None:
            return auth_err
        try:
            from plugins.kanban.dashboard import plugin_api as kapi

            include_archived = _coerce_request_bool(
                request.query.get("include_archived"), default=False,
            )
            payload = await asyncio.to_thread(
                kapi.list_boards, include_archived=include_archived,
            )
            return web.json_response(payload)
        except Exception as exc:
            return self._handle_kanban_exception(exc)

    async def _handle_kanban_board(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_kanban_auth(request)
        if auth_err is not None:
            return auth_err
        try:
            from plugins.kanban.dashboard import plugin_api as kapi

            include_archived = _coerce_request_bool(
                request.query.get("include_archived"), default=False,
            )
            payload = await asyncio.to_thread(
                kapi.get_board,
                tenant=request.query.get("tenant"),
                include_archived=include_archived,
                board=request.query.get("board"),
                workflow_template_id=request.query.get("workflow_template_id"),
                current_step_key=request.query.get("current_step_key"),
            )
            return web.json_response(payload)
        except Exception as exc:
            return self._handle_kanban_exception(exc)

    async def _handle_kanban_stats(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_kanban_auth(request)
        if auth_err is not None:
            return auth_err
        try:
            from plugins.kanban.dashboard import plugin_api as kapi

            payload = await asyncio.to_thread(
                kapi.get_stats, board=request.query.get("board"),
            )
            return web.json_response(payload)
        except Exception as exc:
            return self._handle_kanban_exception(exc)

    async def _handle_kanban_assignees(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_kanban_auth(request)
        if auth_err is not None:
            return auth_err
        try:
            from plugins.kanban.dashboard import plugin_api as kapi

            payload = await asyncio.to_thread(
                kapi.get_assignees, board=request.query.get("board"),
            )
            return web.json_response(payload)
        except Exception as exc:
            return self._handle_kanban_exception(exc)

    async def _handle_kanban_tasks(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_kanban_auth(request)
        if auth_err is not None:
            return auth_err
        try:
            from plugins.kanban.dashboard import plugin_api as kapi
            from hermes_cli import kanban_db

            status = request.query.get("status") or None
            assignee = request.query.get("assignee") or None
            tenant = request.query.get("tenant") or None
            include_archived = _coerce_request_bool(
                request.query.get("include_archived"), default=False,
            )
            limit_raw = request.query.get("limit")
            limit = int(limit_raw) if limit_raw else None
            order_by = request.query.get("order_by") or None
            board_param = request.query.get("board")

            def _list_tasks_sync() -> dict:
                board = kapi._resolve_board(board_param)
                conn = kapi._conn(board=board)
                try:
                    tasks = kanban_db.list_tasks(
                        conn,
                        status=status,
                        assignee=assignee,
                        tenant=tenant,
                        include_archived=include_archived,
                        limit=limit,
                        order_by=order_by,
                    )
                    summaries = kanban_db.latest_summaries(conn, [t.id for t in tasks])
                    return {
                        "tasks": [
                            kapi._task_dict(t, latest_summary=summaries.get(t.id))
                            for t in tasks
                        ],
                        "count": len(tasks),
                    }
                finally:
                    conn.close()

            return web.json_response(await asyncio.to_thread(_list_tasks_sync))
        except Exception as exc:
            return self._handle_kanban_exception(exc)

    async def _handle_kanban_create_task(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_kanban_auth(request)
        if auth_err is not None:
            return auth_err
        body, body_err = await self._request_json_dict(request)
        if body_err is not None:
            return body_err
        try:
            from plugins.kanban.dashboard import plugin_api as kapi

            status = body.pop("status", None)
            if status is not None:
                if status != "triage":
                    raise ValueError("create status supports only triage; use PATCH for transitions")
                body["triage"] = True
            if body.get("assignee") == "":
                body["assignee"] = None
            payload = kapi.CreateTaskBody.model_validate(body)
            result = await asyncio.to_thread(
                kapi.create_task, payload, board=request.query.get("board"),
            )
            return web.json_response(result)
        except Exception as exc:
            return self._handle_kanban_exception(exc)

    async def _handle_kanban_patch_task(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_kanban_auth(request)
        if auth_err is not None:
            return auth_err
        body, body_err = await self._request_json_dict(request)
        if body_err is not None:
            return body_err
        try:
            from plugins.kanban.dashboard import plugin_api as kapi

            payload = kapi.UpdateTaskBody.model_validate(body)
            task_id = request.match_info["task_id"]
            # Call the private impl (NOT the FastAPI-decorated update_task):
            # human_approved is a real kwarg here, computed from the verified
            # X-Hermes-Human-Approval header. The decorated route hard-wires
            # False so the no-auth dashboard path can't bind it from a query.
            result = await asyncio.to_thread(
                kapi._update_task_impl,
                task_id,
                payload,
                board=request.query.get("board"),
                human_approved=self._kanban_human_approved(request),
            )
            return web.json_response(result)
        except Exception as exc:
            return self._handle_kanban_exception(exc)

    async def _handle_kanban_add_comment(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_kanban_auth(request)
        if auth_err is not None:
            return auth_err
        body, body_err = await self._request_json_dict(request)
        if body_err is not None:
            return body_err
        try:
            from plugins.kanban.dashboard import plugin_api as kapi

            payload = kapi.CommentBody.model_validate(body)
            task_id = request.match_info["task_id"]
            result = await asyncio.to_thread(
                kapi.add_comment,
                task_id, payload, board=request.query.get("board"),
            )
            return web.json_response(result)
        except Exception as exc:
            return self._handle_kanban_exception(exc)

    async def _handle_kanban_dispatch(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_kanban_auth(request)
        if auth_err is not None:
            return auth_err
        try:
            if request.query.get("board") == "guard-regression-probes":
                return web.json_response({"error": "diagnostic board cannot dispatch"}, status=403)
            from plugins.kanban.dashboard import plugin_api as kapi

            max_raw = request.query.get("max")
            max_n = int(max_raw) if max_raw else 8
            dry_run = _coerce_request_bool(request.query.get("dry_run"), default=False)
            result = await asyncio.to_thread(
                kapi.dispatch,
                dry_run=dry_run,
                max_n=max_n,
                board=request.query.get("board"),
            )
            return web.json_response(result)
        except Exception as exc:
            return self._handle_kanban_exception(exc)

    def _handle_kanban_exception(self, exc: Exception) -> "web.Response":
        try:
            from fastapi import HTTPException
            from pydantic import ValidationError
        except Exception:
            HTTPException = None  # type: ignore[assignment]
            ValidationError = None  # type: ignore[assignment]

        if HTTPException is not None and isinstance(exc, HTTPException):
            return self._http_exception_response(exc)
        if ValidationError is not None and isinstance(exc, ValidationError):
            return web.json_response({"error": exc.errors()}, status=422)
        if isinstance(exc, ValueError):
            return web.json_response(_openai_error(str(exc)), status=400)
        logger.exception("[api_server] kanban endpoint failed")
        return web.json_response(_openai_error(str(exc)), status=500)

