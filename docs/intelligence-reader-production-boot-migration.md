# Production boot migration admission

## Real EC2 reboot evidence — 2026-12-07

Operator-provided terminal receipt, run 5041a9341311, exact source
af9b236219c6947cd517f8361dec8788449b0206 (merged #283).
Package SHA256 eb7bad0289ee9c0af3d9a24cd27879bd075e7804dca197c204d0ac2cfbdd546d.
Initial kernel boot ID 4cbc91a6-8ce2-45db-8543-a627493d1770;
subsequent boot ID a51289a2-5cc2-4ea7-9e80-8c5005d0cd30.
Final receipt PASS REAL_EC2_REBOOT_GUARDS_RECOVERY_UFW_PASS:
package manifest, synthetic resource publication, distinct boot ID,
pre-daemon guards, automatic recovery, exact ownership and ledger,
UFW reload and repeated recovery all passed. Serial console capture
failed on Windows charmap encoding; not independently archived.
CloudFormation independently observed DELETE_COMPLETE for group,
instance, profile and role. EC2 i-0980102d6cb1fa1ad confirmed terminated;
no matching rehearsal bucket remained. This is a synthetic EC2 trial,
not actual production migration or proof of a running supplier capture.

## Production read-only inventory

SSM 543a5e66-fd54-4f37-8769-0de15d9c29ad and
e6e9add3-4ec5-49fd-8f67-e2bc2e1c3033:
WordPress/MariaDB healthy; Docker active PID 758, InvocationID
c78d03a5e164465e9cad560315d06eee. No labelled research containers or
networks. Prior live-pilot recovery active/exited and enabled. No new
boot units or release directory. Live-egress state absent.
Guarded run pilot-9926ffa9e5570135 and staged run
pilot-ci-stage-b58c6006b1c5ad3b expired, manifests match their digests
and compared fields; passwords/PKI absent and ledgers present.
Guarded intent boundary matches stop intent; table present with eight
objects (not a complete rule verification in this SSM observation).
Two other historical stop tables were observed; do not remove them or
claim the new unit restores them. Reader profile and anchor separately
verified disabled. No activation, provider calls or production mutations.

## Migration gate

The new read-only preflight must run from independently reviewed source
and exact runtime imports on production before any install. It uses
existing lifecycle locks, strict source loaders, exact immutable Docker
IDs and global pilot label inventory, prior recovery unit/link, known
private file absence, exact scoped kernel verification and commercial
container/daemon identity. It does not call recovery or create locks.
Unit contracts run in CI; exact production invocation remains pending.
The script intentionally rejects existing release directory, so run it
before staging that directory (e.g. from a private temporary source
bundle). A successful result is point-in-time and does not authorize
installation or eliminate late creates. AWS identity must be independently
checked, and all launchers must remain inhibited through the transaction.

Production hard Docker dependencies can block commercial restart if a
durable research intent is invalid. Before enabling them, review this
availability tradeoff, verify historical guards and creator quiescence,
pin prior unit and manifest hashes, and stage only exact reviewed bytes.
Keep the old recovery service and guard tables intact until a separately
tested production transaction is admitted. Do not restart Docker or
remove durable evidence to make an installation pass.
