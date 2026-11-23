"""Nick-Core irreversible-action policy retained across runtime updates.

These plugin families mix irreversible or unverified acts. They need a fresh
human decision, never a remembered category grant. Reversible development rules
remain under the existing scoped approval policy.
"""

APPROVAL_POLICY_VERSION = "nick-irreversible-v1"
_FRESH_HUMAN_RULES = frozenset({
    "terminal.external_message", "terminal.github_publish",
    "terminal.network_device_change", "terminal.ssh_macbook",
    "terminal.destructive_delete", "file.delete",
    "file.write.source_of_truth", "file.write.secret", "file.write.sensitive",
})


def is_nonpersistent_plugin_rule(key: str) -> bool:
    if not isinstance(key, str):
        return False
    raw = key.removeprefix("plugin_rule:")
    return raw.split(".scope.", 1)[0] in _FRESH_HUMAN_RULES


def persistent_keys(patterns):
    return {key for key in patterns if not is_nonpersistent_plugin_rule(key)}
