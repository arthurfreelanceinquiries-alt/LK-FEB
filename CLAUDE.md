# Harness Adapter

`AGENTS.md` is the canonical repository contract. Follow it before acting.

When Arthur says **"lanjut"** or **"continue"**, execute the Cross-Harness Session Bootstrap in `AGENTS.md`: read `.agent/CURRENT_TASK.md`, project state, decisions, open tasks, and Git state. Do not ask Arthur to paste an old prompt.

For **PORTAL LK-FEB** engineering work (separate lane), also read `docs/agent/AI_RELAY.md`, `docs/agent/PORTAL_HANDOFF.md`, and `docs/agent/PORTAL_SPEC_INDEX.md`, verify both local/remote Git states without mutating them, and do not mix Portal engineering into the administrative task queue. If ambiguous, ask which lane.

Load only task-relevant context. Preserve unrelated dirty work. Do not deploy, publish, commit, push, reset, clean, or perform destructive actions unless explicitly authorized.
