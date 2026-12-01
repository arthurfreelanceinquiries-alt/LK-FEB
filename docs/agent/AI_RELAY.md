# AI Relay — LK-FEB / PORTAL LK-FEB 2.0

Purpose: one durable engineering handover across ChatGPT, Antigravity, OpenCode, Claude Code and any agent that can read GitHub or the same local worktree. This protocol does not share model sessions, rotate credentials, pool quotas, or bypass provider limits.

## Authority and routing

- `AGENTS.md` remains the canonical repository contract. `DECISIONS.md` and approved ADRs govern decisions; do not override them with a checkpoint or a chat summary.
- Administrative work: existing `task`, `.agent/CURRENT_TASK.md`, `OPEN_TASKS.md`, `PROJECT_STATE.md`, and `00_DASHBOARD_SECOND_BRAIN.md`. Do not change that queue to represent Portal engineering.
- Portal work: `PORTAL_HANDOFF.md` is the shared active checkpoint and `PORTAL_SPEC_INDEX.md` is the product baseline index; actual application files and release evidence belong to `arthurfreelanceinquiries-alt/portal-bem-feb-ukrida`. Use its own instructions too.
- Full v1.4 blueprint is a controlled artifact, not approved public content. Obtain the exact ZIP through the owner-approved private storage or from the owner, verify its SHA-256 in the index, and open only the relevant sections. If unavailable, stop work that depends on it. Do not infer missing requirements from the index.
- If a bare “lanjut” could mean two active tasks, ask which lane. If Portal is clearly the current task, use this checkpoint; do not select an unrelated administrative task. Do not overwrite an active local task.

## Start / resume

1. Read AGENTS.md, PROJECT_STATE.md, DECISIONS.md, OPEN_TASKS.md and this protocol. For Portal read PORTAL_HANDOFF.md, PORTAL_SPEC_INDEX.md, the indicated issue/PR/commit if present, and relevant private specifications. Read the organizational dashboard as required by AGENTS.md.
2. Verify the latest remote checkpoint ref and its commit. On a local coding agent inspect both worktrees (`git status --short`, `git branch --show-current`, `git rev-parse HEAD`, recent commits), without pulling or changing branches. Optionally run `py -B execution/relay.py resume --app <path-to-portal>` on Windows (or `python3 execution/relay.py resume --app <path-to-portal>` on Linux/macOS) from LK-FEB; pass `--strict` to exit non-zero on detected drift or staleness. A remote-only reviewer cannot inspect an unshared local worktree: mark that limitation explicitly.
3. Compare actual app HEAD, branch, dirty state and any published WIP/PR against the checkpoint. `relay.py resume` checks local worktree SHAs, branches, local tracking refs (`@{u}` / `origin/main`), and `PORTAL_HANDOFF.md` content hash for drift; if changed, stale, or another agent is writing, stop and reconcile. Do not apply a checkpoint for a different branch or commit blindly.
4. Only one active writer per task. A second AI may review a pinned snapshot read-only. The human confirms handover/ownership; never assume a previous agent stopped just because its quota ended. `relay.py checkpoint` refuses conflicting local draft ownership unless `--confirm-handover` is passed, and supports `--expected-revision <N>` against accidental local clobbering. **Local ownership checks apply only to the current machine and do NOT provide distributed locking across computers.** No automatic claim, cross-provider switching, or background process in v1.x.
5. Continue exactly the stated next action within its approvals. If status is BLOCKED, only gather authorized evidence to clear that blocker, not implement dependent features. If complete, do not invent another task; follow approved backlog or ask for the next objective.

## Checkpoint early and often

At every completed small slice, before a long operation, when nearing a limit, and before switching providers:

- Capture local evidence with `py -B execution/relay.py checkpoint --app <path-to-portal> --agent Antigravity --task G0-01 --status blocked --next 'Obtain authorized deployment SHA' --blocker 'Deployment SHA not verified'` on Windows (or `python3 execution/relay.py ...` on Linux/macOS; add `--test 'command | result'`, `--blocker '...'`, `--expected-revision <N>`, and `--confirm-handover` on human-approved local handover). It writes only to the gitignored `.agent/PORTAL_HANDOFF.draft.md` and automatically preserves the previous local draft under gitignored `.agent/PORTAL_HANDOFF.history/` to prevent silent checkpoint loss. No credential, diff, or raw test logs are automatically collected; local changed paths and user-supplied text may still be sensitive.
- Checkpoint must identify both repo refs, task and PR IDs, objective, completed changes, files, commands/results (or NOT RUN), next smallest action, blockers, approvals, and actual WIP location. Do not equate a local checkpoint with remote durability.
- For the same computer, the next agent can inspect the local draft and dirty worktree. For another computer or ChatGPT, review and redact a shared checkpoint in `docs/agent/PORTAL_HANDOFF.md`; run `py -B execution/relay.py lint-shared` (or `python3 execution/relay.py lint-shared`) as a heuristic pre-check before publication. **Passing `lint-shared` does NOT replace mandatory human privacy review.** With explicit owner approval, preserve code in a named private/appropriate branch or draft PR in the app repo and publish the safe checkpoint to LK-FEB. Use pinned SHAs and branch/PR references, not a mutable link alone. Never copy PII, credentials, signed documents, private Drive IDs, raw logs, confidential security findings, or raw chat history into public GitHub.
- Before publishing, inspect the latest shared checkpoint again; if another agent changed it, reconcile manually. Use non-force updates and compare current refs. A code checkpoint is not a deploy; no auto merge or auto release.
- If quota ends abruptly, the next local agent reads actual git status and the most recent draft, then reconstructs a checkpoint. Remote-only agent must stop if the needed WIP was not shared; never claim to have recovered unpushed work. The protocol cannot guarantee preservation of edits that were never saved.

## Roles and switching

ChatGPT: planning, review, PRD alignment, remote checkpoint review; no claims of local execution without actual access. Antigravity/OpenCode/Claude Code: local implementation and actual test evidence; use supported account/provider access independently. A different agent reviews a pinned diff against acceptance criteria. If limits are reached, switch to another available authorized provider, without scraping sessions or evading quotas.

Suggested single prompt after setup: “Lanjut PORTAL LK-FEB. Baca AGENTS.md dan docs/agent/AI_RELAY.md di LK-FEB, lanjutkan PORTAL_HANDOFF.md sesuai gate; verifikasi Git lokal/remote dan jangan ulang pekerjaan yang sudah terbukti selesai.” For a remote-only AI give the LK-FEB repo URL and the shared branch/PR/ref.

## Release boundaries

G0 is source reconciliation, not a feature implementation. Verify the canonical baseline before making changes. Do not weaken existing security controls. Keep no automatic pull, checkout, reset, clean, commit, push, publish, schema change, production migration, deploy, paid activation, permissions change or external message. Owner approval is operation-specific. Public repo privacy review remains a separate owner task.
