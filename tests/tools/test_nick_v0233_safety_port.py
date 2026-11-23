"""Focused checks for the v0.23.3 safety port. Not a full suite."""

from agent.model_metadata import grok_supports_reasoning_effort, is_grok_47_family
from plugins.kanban.dashboard.plugin_api import _reopen_needs_human
from tools.approval_policy import is_nonpersistent_plugin_rule, persistent_keys


def test_irreversible_plugin_rules_are_not_remembered():
    key = "plugin_rule:terminal.destructive_delete.scope.session"
    assert is_nonpersistent_plugin_rule(key)
    assert "plugin_rule:file.write.secret" not in persistent_keys({key, "plugin_rule:file.write.secret", "rm -rf"})
    assert persistent_keys({key, "rm -rf"}) == {"rm -rf"}
    assert not is_nonpersistent_plugin_rule("plugin_rule:terminal.ordinary")


def test_grok_47_effort_does_not_enable_unrelated_family():
    assert grok_supports_reasoning_effort("grok-4.7")
    assert grok_supports_reasoning_effort("x-ai/grok-4.7-fast")
    assert is_grok_47_family("grok-4.7")
    assert not grok_supports_reasoning_effort("grok-4.70")
    assert grok_supports_reasoning_effort("grok-4.6")


def test_held_card_cannot_reopen_without_human():
    assert _reopen_needs_human(None, "t", "blocked", "ready", False)
    assert _reopen_needs_human(None, "t", "review", "todo", False)
    assert not _reopen_needs_human(None, "t", "blocked", "ready", True)
    assert not _reopen_needs_human(None, "t", "blocked", "done", False)
    assert not _reopen_needs_human(None, "t", "todo", "ready", False)
