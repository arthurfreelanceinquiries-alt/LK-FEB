# PORTAL LK-FEB — shared engineering checkpoint

Updated: 2026-12-01 WIB
Task: G0-01
Status: BLOCKED (G0 production parity pending; Track B isolated Sprint 1 complete on feat/portal-v2-foundation)
Owner / active writer: Codex (owner-approved handover from Antigravity)
Baseline: Grand Master Blueprint v1.4; see PORTAL_SPEC_INDEX.md

## Objective
Maintain `G0-01` source reconciliation gates (deployed build parity and live migration/RLS verification) while continuing isolated Portal LK-FEB 2.0 vertical-slice development on `feat/portal-v2-foundation` with synthetic fixtures only. Preserve existing `main` branches, production releases, security controls, and legacy workspaces.

## Public references
- LK-FEB admin main inspected: e39f364ab61046620aa60d149c740cca98baf000.
- Portal app main inspected: 9e207d07ddc8230c750ee2875077f03dd312664d.
- LK-FEB relay PR #1 (`feat/ai-relay-v1`, Draft, unmerged): hardened through `f2dbfe257e40efd4b7167b18b56d7f3cb79c125d` prior to this handover update.
- Application WIP branch / PR / issue: `portal-bem-feb-ukrida` branch `feat/portal-v2-foundation` @ `ab9c86e4700f6f142376cf7279b7a7f203d8429b` (pushed; isolated synthetic Sprint 1 slice; not merged to `main`).
- Local app HEAD/branch/dirty state: `feat/portal-v2-foundation` @ `ab9c86e4700f6f142376cf7279b7a7f203d8429b`, clean working tree at handover.
- Deployment parity: NOT VERIFIED (`G0-01` remains BLOCKED pending verified deployed build SHA and live database migration/RLS evidence).

## Completed / evidence
- Planning baseline v1.4 checksums verified privately outside Git repositories.
- Track A (AI Relay v1.2, `feat/ai-relay-v1` @ `f2dbfe257e40efd4b7167b18b56d7f3cb79c125d`): atomic cross-platform local interprocess lock, mandatory `--expected-revision`, SHA-256 content-level worktree fingerprints, fail-closed ancestry verification, and private temp/lock directory.
  - `py -B -m unittest discover -s tests -p "test_relay.py" -v` (Windows Python 3.15.2 and Python 3.11.16): `30 passed, 0 failed, 2 skipped` (unprivileged OS symlink tests skipped with `WinError 1314`; live NTFS junction and concurrent-writer tests passed).
- Track B (Portal LK-FEB 2.0 Sprint 1, `feat/portal-v2-foundation` @ `ab9c86e4700f6f142376cf7279b7a7f203d8429b`): 17 new files and 2 modified files, zero new npm dependencies (`package-lock.json` untouched).
  - Delivered design tokens (`src/v2/styles/tokens.css`), UI primitives (`src/v2/ui/primitives.jsx`), responsive app shell (`src/v2/layout/PortalShell.jsx`), Member Dashboard (`MemberDashboardView.jsx`), Unified Calendar with Agenda/Day/Week/Month views and Smart Slot Finder (`UnifiedCalendarView.jsx`), Tasks Workspace with KPI-isolated Org vs Personal tabs (`TasksWorkspaceView.jsx`), 3-step SISFO Schedule PDF Import with preview/confirm/rollback (`SisfoImportView.jsx`), typed contracts (`portalContracts.js`), deterministic synthetic fixtures (`syntheticFixtures.js`), pure-JS conflict engine (`scheduleConflictEngine.js`), and pure-JS PDF parser supporting uncompressed and FlateDecode streams (`sisfoPdfParser.js`).
  - `npm test` (`node --test tests/*.test.mjs`): PASS (`15 passed, 0 failed, 0 skipped` — contracts, conflict engine, SISFO PDF parser, Vite SSR render smoke).
  - `npx oxlint src/main.jsx src/v2 tests`: PASS (`0 warnings, 0 errors` across 17 files).
  - `npm run build` (`vite build`): PASS (`built in 312ms, 0 warnings, 0 errors`).
  - Live desktop/mobile browser visual screenshots: NOT RUN (remote browser debugging unavailable in handover environment; SSR render smoke test passed).

## Next smallest action
Codex assumes active writer role on the isolated development workspace:
1. Verify `LK-FEB` (`feat/ai-relay-v1`) and `portal-bem-feb-ukrida` (`feat/portal-v2-foundation` @ `ab9c86e4700f6f142376cf7279b7a7f203d8429b`) are clean, run `py -B execution/relay.py resume --app <app-workspace-path>`, and verify `npm test`, `npx oxlint src/main.jsx src/v2 tests`, and `npm run build` pass.
2. Perform desktop/mobile (360px/390px/1440px) visual QA on Sprint 1 if a browser environment is available.
3. Implement Sprint 2 vertical slices on `feat/portal-v2-foundation` using synthetic fixtures only, guided by the private Blueprint v1.4 package:
   - Class Attendance Journal & Exceptions (PR-26, PR-29)
   - Program Workspace (PR-03)
   - Rundown Builder & Live Runsheet (PR-05)
4. Keep `G0-01` production parity BLOCKED until verified deployment SHA and live migration/RLS evidence are supplied by the owner. Before saving a local private checkpoint after takeover on the same machine, check the active local draft revision and pass `--expected-revision <current-rev> --confirm-handover`.

## Gates and approvals
- Owner authorized Track A commits on `feat/ai-relay-v1` (keep Draft PR #1 unmerged) and isolated Track B application development on `feat/portal-v2-foundation` using synthetic fixtures only.
- `G0-01` production reconciliation remains BLOCKED: do not modify `main` on either repository, do not force push, do not execute legacy `supabase_schema.sql`, do not connect to production databases, do not deploy, do not activate paid services, and do not publish private Blueprint contents, internal evidence, security findings, or personal data.

## Handover update contract
Replace mutable sections after verifying current refs and previous checkpoint. Record commands and actual test results or NOT RUN. Preserve history via Git when publication is explicitly approved. Redact internal evidence, security findings and personal data before any public publication. Keep unshared edits and private draft information local or in an authorized private location.
