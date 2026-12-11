# Bakatá DX & QA platform backlog

Persistent backlog for the five-agent developer platform. Status is updated in
each delivery PR; evidence lives in `docs/developer-toolkit.md`, `qa/` and the
local JSON bundles written by `scripts/dev_domains.py evidence`.

Legend: `done`, `in-progress`, `next`, `blocked`, `deferred`.

## P0 — Consolidación

| Item | Status | Evidence / next action |
|---|---|---|
| Developer Toolkit merged in `main` | done | PR #372, merge `e6c4b16`; Full CI success on `94cf98c` |
| Skills discoverable by OpenCode | done | `.opencode/skills/bakata-dev-toolkit`, `.opencode/skills/bakata-sandbox`; `test_dev_skills` |
| Commands available from `bci.py` | done | `doctor`, `preflight`, `quick`, `domain`, `evidence`, `bench`, `sandbox`, `slots`, `inventory` |
| Git Windows/WSL `core.worktree` guard | done | `dev_doctor.core_worktree_check`, `dotgit_check` |
| Session recovery (git locks, slot leases) | done | `dev_inventory` lock scan; `dev_slot prune`; stale-PID and TTL tests |
| Safe worktree/branch/pending inventory | done | `scripts/dev_inventory.py`, JSON output, 100 toolkit tests |
| Reclaimable-space inventory | done | Docker `system df` + cache stats; ~11.4 GB reclaimable observed |
| Cleanup dry-run by default | done | `dev_inventory --clean-cache` plans; `--apply --yes` required |
| Adoption contract for agents 1/2/3/5 | in-progress | `adoption` audit delivered; Bakata-DX is 136 commits behind main and Bakata-WA is 20 behind with an older toolkit |
| Bakatá Agent Bus (BAB) | in-progress | `scripts/bab.py`, `docs/agent-bus.md`, OpenCode skill; mailboxes A1-A5, immutable JSON, ACK/dedup, state/board, bounded wait |
| Five-agent bus concurrency | done | 25 simultaneous sends, concurrent ACK (1 acked + 4 already), 5 CLI processes, stale-temp repair, worktree isolation; 27 tests on Windows and WSL |
| Agent registration visibility | done | `board` reports `registered: X/5` from worktree/responsibility; shared README documents adoption for A1-A5 |
| A6 Payments & Checkout support | done | Configurable `agents.json` registry; `bab agents add A6 --name "Payments & Checkout"` left A1-A5 state hashes and mailbox counts unchanged |
| Five-agent registration | done | Board observed **5/5**: A1 gentle-river, A2 crisp-cactus, A3 commercial-preflight-readback, A4 jolly-moon, A5 Bakata-WA |
| OpenCode session supervisor | done | `dev_supervisor.py`: verified agent→session→worktree registry, per-session lock, dedupe, cooldown/backoff, global + per-agent budget (max 2), model allowlist, concurrency and STOP; official session/active/prompt API. Real bounded reactivation on a temporary SubQ Free test session (1 of 3): pending request → fixed prompt → inbox read → response → ACK, `open` 1→0; second cycle deduplicated; STOP verified. No productive session reactivated |
| Supervisor dependency demonstration | done | Real test session resolved an A3→A1 dependency without human intervention; isolated fake-runner tests keep the same flow reproducible |
| Agent observability metrics | done | `bab metrics --json` (types, open/acked-unanswered, cycles, stale, blockers, handoffs) and `bab aggregate` (`bakata-bab-aggregate-v1`) + collector S3 dry-run for Control; no Control portal implementation |
| Central coordination workspace | done | `bab workspace`: agents/sessions/worktrees, tasks with dependencies and cycle rejection, cooperative claims with TTL, checkpoints, sandboxes/ports, reactivation candidates and Control counts; 17 tests |
| Message triage and accumulation control | done | `inbox --triage` (action/resolved/informational, priority order), `ack --informational`, `wait --actionable`, workspace `pending_triage`; an ACK never resolves a request |
| Dropify PROD HTTP block | in-progress | Browser evidence on the Dropify admin page; root cause is the global HTTP block without a centralized `WP_ACCESSIBLE_HOSTS` (Dropify + Mercado Pago). Wrong `http_request_host_is_external` fallback withdrawn after review; real-WordPress `block_request()` probe now reproduces and resolves the block. Deployment needs A3/A1 authorization |

## P1 — CI/CD

| Item | Status | Evidence / next action |
|---|---|---|
| CI timing and cache audit | done | `docs/ci/timing-audit-2026-12-09.md` + `dev_ci_audit.py` (`bci.py ci-audit`) |
| Foundation checks optimization | done | actionlint binary cache: `offline_contracts` 69 s -> 59 s (-10 s) |
| Full CI optimization | done | Playwright shell cache: browser setup 48 s -> 34 s (-29 %); critical-path headroom is now ~20 s |
| Topology V3 decision | done (deferred) | 2026-12-09 decision: keep V2 (A) until Control activation; re-evaluate C with a coordinated migration and benchmarks |
| V3 option C reproducible evaluation | done | `topology-project` harness from ci-audit: A 168 s, B 148 s (−20), C 141 s (−27); C costs +174 s of runner time |
| Dropify catalog validation | deferred | Audited: critical path is real install/activate coverage; pre-baking or sharing the store would reduce what is validated |
| Playwright runtime reuse | done | Shell-only CI cache: restore 14.5 s -> 8.0 s (-45 %), browser setup 48 s -> 34 s (-29 %) |
| Smart test selection without coverage loss | in-progress | Local `quick --domain auto`; Full CI coverage unchanged |
| Parallelization / failure diagnostics | in-progress | `bci.py resume`, `dev_domains` domain output, evidence bundles |
| Reproducible benchmarks | done | `dev_bench.py --repeat/--baseline/--compare` |

## P1 — Calidad integral

| Item | Status | Evidence / next action |
|---|---|---|
| Control E2E | done | `e2e run control-portal`: read-only inventory UI with a simulated backend |
| Intelligence E2E | done | `e2e run intelligence`: acquisition + visible Dropify export |
| WooCommerce E2E | done | `e2e run catalog|commerce|account` pass against sandbox |
| Customer Service E2E | done | `e2e run customer-service`: WhatsApp foundation contract |
| Reusable E2E runner + isolated base URL | done | `dev_e2e.py`; all browser scripts honor `BAKATA_QA_BASE_URL` |
| Migrations / HPOS / rollback / recovery | done | `e2e run recovery`: HPOS enable/sync/mutate/disable + DB export/import restore |
| Release identity / dynamic startup / rollback recovery | done | `e2e run release-recovery`: 18/18 release-executor tests under WSL + composite-runtime startup contract; coordinated with Agent 3's runtime docs |
| WP/Woo/DB independent reproduction | done | `e2e run runtime-rehearsal`: isolated WP/MariaDB migration + recovery, PASS 28.9 s |
| Production runtime adapter proof | blocked | Requires uid-0 release custody + MP official/candidate ZIPs (hashes documented in `docs/developer-toolkit.md`); WSL has no passwordless sudo, so it correctly stops at `untrusted-release-custody`. Run on a host with that custody |
| Provider failure fixtures | done | `e2e run provider-failures`: Moto Dynamo conditional-write mutations (14/14 detected) |
| Action Scheduler E2E | done | `e2e run scheduler`: action queued, callback executed (`result=ran`), queue empty afterwards |
| Commercial contracts E2E | done | `e2e run commercial-contracts`: 12/12 PHP checks (inventory, webhooks, payments, orders, logistics, post-sale, privacy, BCC journey) in the pinned PHP image, 9.0 s. Synthetic fixtures, not production evidence |
| Reusable fixtures + independent sandboxes | done | `dev_sandbox`, per-instance project isolation |
| Security/performance/contract/UX regression | in-progress | `domain security`, analytics E2E, performance-seo, design system checks |

## P2 — Productividad

| Item | Status | Evidence / next action |
|---|---|---|
| RAM limits for heavy work | done | `dev_slot` (2 slots on 16 GB), sandbox memory caps |
| CPU/Docker disk optimization | in-progress | Inventory reports shared reclaimable space; guarded per-project cleanup (`--docker-apply`, dry-run default) delivered; pruning shared images/build cache still needs operator authorization |
| Tool evaluation | done | Composer, WP-CLI, Mailpit, Moto, DuckDB, Playwright, Trivy, zizmor, actionlint |
| Reduce manual diagnosis | done | `dev_doctor` 3.4 s, `preflight` 3.7 s |
| Reduce repeated CI queries | done | `ci-status` caches `gh run list` for 60 s: 1.46 s fresh -> 0.32 s cached (-78 %) |
| Operational documentation | in-progress | `docs/developer-toolkit.md` kept with measurements |

## Current measurements (2026-12-09)

| Operation | Result |
|---|---|
| `bci.py fast` | pass, ~10-12 s on Windows |
| `dev_doctor` | ~3.4 s |
| `bci.py preflight` | ~3.7 s (-75 % from 14.7 s) |
| Toolkit unit tests | 100 tests OK |
| `dev_inventory` (74 worktrees) | ~4.4 s (-71 % from 15.2 s serial) |
| Sandbox `control` memory | 151.7 MiB (cap 1408 MiB) |
| Local E2E `catalog` / `commerce` / `account` | 94.2 s / 145.2 s / 191.8 s (all pass) |
| Local E2E `analytics` / `intelligence` / `customer-service` | 14.1 s / 3.2 s / 0.2 s (all pass) |
| Local E2E `account` / `recovery` | 191.8 s / 86.0 s (both pass) |
| Local E2E `control-portal` / `provider-failures` | 5.4 s / 105.6 s (both pass) |
| Local E2E `scheduler` | 26.6 s (pass) |
| Adoption audit (3 filtered worktrees) | 12.7 s |
| BAB test suite | 33 tests OK on Windows and WSL |
| BAB collector tests | 8 tests OK |
| Supervisor tests | 21 tests OK |
| Supervisor live test | 1 reactivation (max 3), SubQ Free test session, 115 s, `open` 1→0, no productive session touched |

## Conventions

- Never delete branches, worktrees or historical files without explicit
  authorization; inventory is read-only.
- Cleanup only targets the Bakatá cache, dry-run first.
- Full CI remains the required gate before merging to `main`.
- One worktree per agent; one Compose project per `(worktree, environment)`.
