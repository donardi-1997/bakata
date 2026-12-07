# BIF-01B guarded rehearsal boot recovery candidate

The pre-Docker unit restores only the durable independent emergency stop for
the fixed guarded-rehearsal state. It does not parse the potentially corrupt
shape manifest, access Docker, obtain credentials, or grant egress. The
post-Docker unit reconciles owned resources using the existing cleanup-only
controller. The rehearsal depends on both units; existing evidence still
prevents replay. No restart, timer, or live activation is introduced.

The pre-Docker unit has RequiredBy=docker.service: **enabling it on a shared
host can block the commercial Docker service on failed recovery**. This is a
candidate, not authorization to install or enable. Verify on a disposable
host first. No reboot, Docker restart, unit installation, or firewall changes
are part of this source change. The scope does not cover prior audit paths or
the future live-egress state.

Acceptance before deployment:
- Validate unit syntax and dependency graph including docker.socket,
  local filesystem and firewall restoration order; ensure no later nftables
  reload removes the stop. Test missing/corrupt stop intent and failed nft
  verification with Docker inactive. Verify the required unit actually
  prevents Docker admission on failure.
- Validate successful boot with the known rehearsal intent, exact retained
  stop rules, and no automatic provider calls or pilot restart.
- Test post-Docker recovery of the exact published IDs. Unknown or recreated
  network IDs remain blocked for explicit reconciliation; do not remove
  barriers or infer API quiescence from an empty inventory.
- Review the shared-host availability impact and separate live scope before
  enabling any dependency in production. Never reboot the commercial store
  merely to exercise this candidate.

This change is not evidence of a real reboot, live reader authentication,
or safe live grant. Unit tests cover pre-Docker decision logic only.
