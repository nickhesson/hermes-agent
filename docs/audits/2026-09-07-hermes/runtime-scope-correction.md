# Runtime scope correction

The original audit selected the open project checkout and traced the dedicated agentbridge launcher. It failed to trace Nick-Core's gateway launcher before drawing an operational recommendation. This was a scope error.

Verified from current local files:

- `/Users/hermes/Library/LaunchAgents/com.nickhesson.hermes.gateway.default.plist` points through `hermes-launchd-filtered.sh` to `/Users/hermes/HermesCommandCenter/workspaces/hermes-catchup-20260831/hermes-agent-v2026.8.31/.venv/bin/hermes`.
- Its working directory is `/Users/hermes/HermesCommandCenter/profiles/nick-core-native`.
- The wrapper ultimately executes its supplied command with `exec "$@"`.
- The target entrypoint uses that checkout's `.venv/bin/python` and imports `hermes_cli.main`.
- Target checkout HEAD: `549390f607d7c22759d9d52f6362f10940878a4f`.
- Target checkout has existing modifications to `contributors/emails/agent@agents-Mac-mini.local`, `hermes_cli/web_server.py`, and `package-lock.json`.
- `/Users/hermes/Library/LaunchAgents/com.nickhesson.hermes.agentbridge.plist` instead references the older `/Users/hermes/HermesProjects/repos/hermes-agent` checkout.
- The Nick-Core target has neither `hermes_cli/autonomy/runner.py` nor `hermes_cli/autonomy/cli.py` nor `docs/autonomy/runner-v1-dry-run.md`. The old-tree CLI failure is not a current Nick-Core regression.

The original build fix and test evidence remain valid for the older audited working tree only. No change was copied to the Nick-Core checkout. Its desktop configs also omit explicit noEmit, but that observation alone does not reproduce the build defect or validate the old patch against the newer tree.

Launcher configuration is not proof of the code already loaded in a running process. Loaded revision, runtime behavior, and a complete audit of this actual gateway target remain unverified. A fresh assessment must use this target and its applicable instructions, distinguish its existing modifications, and rerun relevant checks before issuing a current Nick-Core recommendation.
