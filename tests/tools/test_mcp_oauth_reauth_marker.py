"""Cross-process "needs browser login" state for MCP OAuth.

Background processes (cron ticks, gateway restarts) each build a fresh OAuth
provider. Before this state existed, every one of them re-sent a refresh the
provider had already rejected and logged a full traceback, every few minutes.
"""
import asyncio
import json
import logging
import os
import sys
import time
from unittest.mock import MagicMock

import pytest

pytest.importorskip(
    "mcp.client.auth.oauth2",
    reason="MCP SDK 1.26.0+ required for OAuth support",
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _set_tty(monkeypatch, is_tty: bool) -> None:
    stdin = MagicMock()
    stdin.isatty.return_value = is_tty
    monkeypatch.setattr("tools.mcp_oauth.sys.stdin", stdin)


def _write_tokens(home, name="srv", *, bump_ns: int = 0):
    d = home / "mcp-tokens"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{name}.json"
    p.write_text(json.dumps({"access_token": "a", "token_type": "Bearer", "refresh_token": "r"}))
    if bump_ns:
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + bump_ns))
    return p


def test_marker_applies_only_to_the_rejected_tokens_file(home):
    from tools.mcp_oauth import HermesTokenStorage

    _write_tokens(home)
    storage = HermesTokenStorage("srv")
    assert storage.reauth_required() is False

    storage.mark_reauth_required("rejected")
    assert storage.reauth_required() is True

    # `hermes mcp login` rewrites the tokens file -> marker is stale and removed.
    _write_tokens(home, bump_ns=5_000_000_000)
    assert storage.reauth_required() is False
    assert not storage._reauth_marker_path().exists()


def test_set_tokens_and_remove_clear_marker(home):
    from mcp.shared.auth import OAuthToken
    from tools.mcp_oauth import HermesTokenStorage

    _write_tokens(home)
    storage = HermesTokenStorage("srv")
    storage.mark_reauth_required("rejected")
    asyncio.run(storage.set_tokens(OAuthToken(access_token="new", token_type="Bearer")))
    assert not storage._reauth_marker_path().exists()

    storage.mark_reauth_required("rejected")
    storage.remove()
    assert not storage._reauth_marker_path().exists()


def test_non_interactive_build_fails_fast_on_rejected_tokens(home, monkeypatch):
    from tools.mcp_oauth import HermesTokenStorage, OAuthNonInteractiveError
    from tools.mcp_oauth_manager import MCPOAuthManager

    _set_tty(monkeypatch, False)
    _write_tokens(home)

    # Cached, not-yet-rejected tokens still build a provider (refresh may work).
    assert MCPOAuthManager().get_or_build_provider("srv", "https://example.com/mcp", None) is not None

    HermesTokenStorage("srv").mark_reauth_required("rejected")
    with pytest.raises(OAuthNonInteractiveError, match="rejected by the provider"):
        MCPOAuthManager().get_or_build_provider("srv", "https://example.com/mcp", None)


def test_interactive_build_ignores_marker(home, monkeypatch):
    from tools.mcp_oauth import HermesTokenStorage
    from tools.mcp_oauth_manager import MCPOAuthManager

    _set_tty(monkeypatch, True)
    _write_tokens(home)
    HermesTokenStorage("srv").mark_reauth_required("rejected")
    assert MCPOAuthManager().get_or_build_provider("srv", "https://example.com/mcp", None) is not None


@pytest.mark.parametrize(
    ("status", "interactive", "marked"),
    [
        pytest.param(400, False, True, id="invalid-grant-background"),
        pytest.param(401, False, True, id="unauthorized-background"),
        pytest.param(503, False, False, id="server-error-stays-retryable"),
        pytest.param(400, True, False, id="interactive-can-relogin-now"),
    ],
)
def test_rejected_refresh_marks_tokens(home, monkeypatch, status, interactive, marked):
    import httpx
    from tools.mcp_oauth import HermesTokenStorage
    from tools.mcp_oauth_manager import MCPOAuthManager

    _set_tty(monkeypatch, interactive)
    _write_tokens(home)
    provider = MCPOAuthManager().get_or_build_provider("srv", "https://example.com/mcp", None)

    response = httpx.Response(status, request=httpx.Request("POST", "https://example.com/token"))
    assert asyncio.run(provider._handle_refresh_response(response)) is False
    assert HermesTokenStorage("srv").reauth_required() is marked


def test_sdk_traceback_collapsed_for_non_interactive_only(caplog):
    import tools.mcp_oauth_manager  # noqa: F401 — installs the filter
    from tools.mcp_oauth import OAuthNonInteractiveError

    sdk = logging.getLogger("mcp.client.auth.oauth2")
    with caplog.at_level(logging.DEBUG, logger="mcp.client.auth.oauth2"):
        for exc in (OAuthNonInteractiveError("needs browser"), RuntimeError("boom")):
            try:
                raise exc
            except Exception:
                sdk.exception("OAuth flow error")

    quiet, loud = caplog.records[-2:]
    assert quiet.levelno == logging.WARNING and quiet.exc_info is None
    assert "needs browser" in quiet.getMessage()
    assert loud.levelno == logging.ERROR and loud.exc_info is not None


def test_login_notice_throttled_across_processes(home, monkeypatch):
    from tools.mcp_oauth import HermesTokenStorage

    assert HermesTokenStorage("srv").should_emit_login_notice() is True
    # A new process (fresh storage object) inside the window stays quiet.
    assert HermesTokenStorage("srv").should_emit_login_notice() is False

    real_time = time.time
    monkeypatch.setattr("tools.mcp_oauth.time.time", lambda: real_time() + 7 * 3600)
    assert HermesTokenStorage("srv").should_emit_login_notice() is True


def test_mcp_tool_throttles_only_needs_login_errors(home):
    from tools.mcp_oauth import OAuthNonInteractiveError
    from tools.mcp_tool import _is_needs_login_error, _should_warn_initial_auth_failure

    needs_login = OAuthNonInteractiveError("needs browser")
    wrapped = RuntimeError("transport failed")
    wrapped.__cause__ = needs_login
    assert _is_needs_login_error(wrapped) is True

    assert _should_warn_initial_auth_failure("srv", needs_login) is True
    assert _should_warn_initial_auth_failure("srv", needs_login) is False
    assert _should_warn_initial_auth_failure("srv", RuntimeError("401")) is True
