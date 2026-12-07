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
