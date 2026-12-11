# C1 loopback access fence (candidate)

A durable root-private transaction-bound latch precedes stopping the existing
socket, proxy service and endpoint-preparation service. All three units refuse
start when the latch exists. The closed state requires no active/pending unit
and no TCP listener on port 8080. Reopen is permitted only after the caller
validates terminal evidence and runtime, then checks the exact loopback
listener. Failed reopening reseals and stops again.

The fence deliberately does not claim to cover other host or app writers:
the actual host route inventory and absence of bypasses must be independently
verified. Existing PHP cron, queues, webhook consumers and external application
writes must be addressed separately. This PR is not installed, no entrypoint
calls it, and no production operation is authorized. Real systemd fixture
proof and package reconciliation remain mandatory.

The candidate fenced_install coordinator holds the shared operations lock from
preflight through closing, outer install, terminal archive validation and
reopening. It uses only the exact prepared descriptor, requires an existing
activation and an explicit reviewed writer-containment check, and requires
private runtime smoke. Uncertain failure intentionally stays latched. The
pre-receipt crash window and recovery/reopening path still need integration.
No live CLI, boot entrypoint or stage-2 activation changes.

The opt-in fenced_recover path accepts only an exact receipt and matching latch.
Pending releases reuse the existing cold or live executor. A cleared terminal
transaction validates its archive, pointer and canonical slot, and never
replays installation. A missing receipt remains intentionally latched for
manual reconciliation. Real boot unit ordering, writer containment, and the
combined fence/transaction crash proof are still required.

Boot handoff is now explicitly split: recover_runtime_for_boot completes
runtime recovery and terminal verification while retaining the latch, then
returns and releases the lock. reopen_after_boot requires the fixed runtime
oneshot active/exited, Result=success, ExecMainStatus=0, and no pending job;
under a fresh lock it revalidates the archive and containment before opening.
The live boot script/unit is deliberately unchanged until the host-specific
containment verifier and actual systemd dependency rehearsal are available.

## Read-only PROD route/writer audit (2026-12-11)

SSM 0d168130-93e7-45c2-a178-18ba5f7e8dd5 and
1fbaf5e2-017d-4a72-a451-3b46816cf240 both Success/0. All six active Nginx
proxy_pass directives point to loopback 8080; no FastCGI or stream directives
matched. WP has no published ports, restart=no; config env contains true
DISABLE_WP_CRON and WP_HTTP_BLOCK_EXTERNAL. Scheduler runner/service/timer
absent, no per-user crontabs, system cron files match no WP/Docker/DB writer
patterns. Only installed MU plugin observed is bakata-mvp-admin-guard.php;
no AS async-disable filter reference was detected there. These are point-in-time
observations, not proof of all writers or of effective runtime constants.
The candidate bounded runner now takes the shared lock before inventory,
refuses persistent access/installation/inner markers and existing in-progress
actions; its service also has marker conditions. Core gains an explicitly
opt-in AS async dispatch filter (BAKATA_C1_DISABLE_ASYNC_RUNNER=true), default
unchanged. This is not proof of actual Action Scheduler endpoint suppression,
complete writer containment, or zero application-side migration effects.
Require A4/A5 review, effective native Woo/AS proof, immutable release binding
and production package reconciliation before any enablement. No scheduler or
production changes were made by the audit.

Native Woo/AS gate proof run 48767889959 PASS, default allow and opt-in deny,
WooCommerce public ZIP SHA256 1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09.
Host verifier candidate adds root-private reviewed policy matching the complete
nginx config digest, loopback routes, cron file hashes, timer unit inventory,
upstream unit digests and inactive scheduler. No policy generated or installed.
This evidence is only one layer: effective application constants, AS execution
endpoints/claims, other host writers and the currently deployed package must
still be reviewed. Do not treat a matching snapshot as complete containment.

The fixed-input release candidate callable selects exactly one composite release
by SHA, checks the newest backup without fallback, binds transaction/correlation
ID to the inspected live topology, and passes the prepared descriptor into the
existing fenced executor under the same operations lock. No live CLI routing
or activation authority is added. Effective application containment must still
be implemented and independently reviewed; the initial C1 activation remains
separate. The existing legacy release gate remains unchanged.

## Initial activation candidate

Initial activation is a distinct same-release transition from the legacy single
network profile to C1. A durable record binds the old container, candidate,
release, DB, gateway image and all network IDs. Before a durable commit the
pure recovery decision restores the legacy original; afterwards the candidate
is verified before retiring the old object. Unknown/unrecorded objects refuse
all mutations. Normal boot refuses the initial-activation journal even with
no C1 policy installed. The journal is retained until a future reviewed
terminal archive and clear operation. Native activation backend, exact runtime
configuration, crash rehearsal and package binding remain outstanding.

InitialExecutor now coordinates initial activation and explicit recovery under
one lock, with journal-before-mutation, access fence, exact inventory checks,
commit-before-retirement and terminal archive-before-clear. The immutable
archive distinguishes committed from rolled-back using the retained phase;
recovery after archive sealing or active-record cleanup verifies without
replaying mutations. Tests use a synthetic backend with actual journal files.
Native legacy/candidate profile, real Docker activation proof, cold startup,
boot integration and independent containment remain required. No live CLI.

InitialRuntime is a separate same-release profile: legacy can have dynamic
base IP, no commercial mount/network; candidate has exact static base/app
endpoints, transaction label and root-managed read-only PKI. Reuses the
immutable runtime builder and anonymous memfd, requires --pull=never.
The original's endpoint/aliases must be preserved or durably bound for
rollback by the next native backend. It does not enable commercial HTTP or
modify config constants. The reviewed release and effective application
configuration are still prerequisites. No live Docker operations performed.

InitialBackend candidate now implements warm exact-ID Docker activation and
rollback using the existing pinned DB/gateway validators. Initial journal also
binds legacy static/dynamic allocation and non-generated aliases; restores
that mode on rollback, with exact live address verification. A different
Docker-assigned address fails closed rather than pretending original recovery.
No database/gateway stop/start or release-pointer changes. Native proof still
required, including real Docker stopped endpoint behavior. Cold activation
recovery and complete application containment remain outside this candidate.

## Initial activation cold recovery and boot handoff

CI 48776851053 passed 15/15 against initial backend 1191630a22ccc43532ab8e2ec525c0d67c662a16: eight warm scenarios, six stopped DB/WP daemon restart scenarios, and initial unit regressions. Gateway readiness was established externally by the isolated fixture; no real host boot or commercial authority was proven.

The candidate initial executor now supports an explicit deferred cold recovery. It seals and verifies an already quiescent access fence without submitting systemd stop/start jobs on dependent units, validates and archives the terminal runtime, and returns with the latch intact. A distinct post-boot callable requires the fixed runtime oneshot active/exited, successful and job-free, then revalidates the terminal archive, closed latch, exact topology and containment under a fresh lock before reopening. It cannot replay pending mutations or recreate a latch for a historical archive. Live boot dispatch, cross-transaction custody, gateway startup, package installation and independent A1/application review remain unapproved.

## Initial activation cross-transaction review

CI 48777604066 passed 18/18 against e29b58657bca3b38f927b45bed6bd3e5165e4b4a, including the fixture systemd runtime handoff. The reviewed candidate now additionally refuses a sibling swap journal, outer installation marker or nonterminal outer receipt before initial activation/recovery and throughout fenced mutations. The socket/proxy/preparation units and scheduler reject a pending initial journal even if the latch has not yet been created. Existing live connections are not claimed closed until the fence verifies unit/listener quiescence; no Docker changes precede that proof. This is a self-review, not independent A1 approval. Production entrypoint, package manifest and effective host/application containment remain outstanding.
