# BIF-01A — live-shaped Docker provisioner rehearsal, 2026-12-07

The internal ShapePlan/ShapeDocker stage creates the actual intended
network shape with distinct private static addresses, a dedicated external
bridge and deny-only host rules installed before bridge creation. DB uses
compact memory/swap caps and tmpfs storage; proxy uses nonroot identity,
read-only mounts, dropped capabilities and no live activation flag.
Worker launch is not part of this stage. Host capacity, subnet and route
review must precede provisioning; the caller owns the exclusive lifecycle
lock. Full intent is fsynced before Docker mutation, and the stopped IDs,
network membership and reserved addresses are checked before publication.
The intent hash is not live network approval. Do not pass the rehearsal
binding to the live launcher. No live provider grant or start path exists
in this module.

SSM 7d34da0c-38f2-4a2a-a78f-add7565236c2 passed at exact 4863da4:
two unit tests and actual production Docker create-only rehearsal passed.
Used the previously installed synthetic-approved immutable image IDs,
not a new live approval. A fresh private root, local synthetic ledger,
short-lived mTLS packages and random disposable DB password were prepared.
Host capacity, nonoverlapping routes/subnets and exact deny rules verified.
Created two stopped containers (DB, proxy), internal isolated and external
deny-only bridges, attached proxy to both, verified static addresses,
caps, storage mounts and exact IDs. Ledger remained ready. Removed exact
stopped containers, both bridges and scoped deny rules after successful
synchronous inventory; removed temporary password/PKI; preserved intent,
binding and ledger. Commercial IDs, start times and health unchanged.
No reader session, secret read, provider call, QA change or image pull.
The initial read-only inventory formatting failed on absent image config
fields; corrected with a selective JSON parser, no host mutation.

Next: hand off the updated proxy image from a successful commit-bound
CI bundle, start DB/doctor with DNS guard installed and proxy gated,
exercise the actual proxy startup and worker capture against a closed
synthetic upstream. Then connect the reviewed one-shot supervisor and
independent recovery to actual Docker provisioning, prove interrupted
creation recovery, and activate the reader identity through the trusted
local controller. Existing synthetic artifacts do not authorize live
execution. Do not reuse the rehearsal state or silently promote the old
proxy. No new infrastructure required for this stopped-stage test.


## BIF-01B guarded isolated reader bootstrap

SSM 5af6bdce-e27c-4aca-af67-b47390464fda passed at exact cd715600:
four unit tests and actual Docker boot rehearsal passed. Fresh live-shaped
scope, exact previously approved synthetic image IDs, root-only ledger,
disposable DB password and mTLS package. The external deny-only firewall
was verified throughout. MariaDB started on the internal private network;
the namespace guard pinned its actual namespace file descriptor, verified
the single connected IPv4 route/no IPv6 default route, installed pre-NAT
raw OUTPUT DNS drops and repeatedly verified them. The nonroot bootstrap
and doctor workers shared the database namespace, were inspected before
start, ran sequentially under compact memory caps, and exited successfully.
Doctor returned LIVE_CANDIDATE_BOOT_PASS. The proxy stayed stopped, no
provider reservation or secret retrieval; the synthetic ledger stayed ready.
Exact containers/networks/firewall rules removed and temporary PKI/password
cleaned. Ledger preserved. Commercial container IDs, start times and health
unchanged. This proves guarded database/worker boot on the actual host,
not the updated proxy startup, live mTLS path or full capture. Independent
systemd integration, late-create recovery and immutable updated proxy
handoff remain required before activation. Do not reuse this audit scope.
