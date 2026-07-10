from hermes_cli.autonomy.sanitizer import redact_payload, redact_text
from hermes_cli.autonomy.signals import signal_from_task

def test_redact_text_common_secret_shapes():
    openai_like = "sk-" + "a" * 12
    github_like = "ghp_" + "b" * 12
    text = "token=" + "abc123" + f" {openai_like} {github_like}"
    redacted = redact_text(text)
    assert redacted is not None
    assert "abc123" not in redacted
    assert openai_like not in redacted
    assert github_like not in redacted
    assert "[REDACTED]" in redacted

def test_signal_from_task_allowlists_raw_payload_and_redacts_body():
    synthetic_secret = "sk-" + "a" * 12
    signal = signal_from_task({
        "id": "t1", "title": "Fix token", "status": "blocked",
        "body": "password=" + "hunter2", "unsafe": synthetic_secret,
    })
    assert signal is not None
    assert "hunter2" not in (signal.body or "")
    assert "unsafe" not in signal.raw_json


def test_redact_payload_redacts_sensitive_key_values():
    payload = {
        "title": "safe title",
        "token": "opaque-value-without-known-prefix",
        "credential": "opaque-credential",
        "private_key": "opaque-private-key",
        "nested": {"client_secret": "also-opaque"},
        "items": [{"authorization": "Bearer opaque"}],
    }

    redacted = redact_payload(payload)

    assert redacted["title"] == "safe title"
    assert redacted["token"] == "[REDACTED]"
    assert redacted["credential"] == "[REDACTED]"
    assert redacted["private_key"] == "[REDACTED]"
    assert redacted["nested"]["client_secret"] == "[REDACTED]"
    assert redacted["items"][0]["authorization"] == "[REDACTED]"
