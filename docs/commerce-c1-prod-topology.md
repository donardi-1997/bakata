# C1 topology integration contract — review candidate

PROD stage 2 is blocked by the exact-single-network and exact-mount invariants
in both boot and upstream resolution, plus the runtime adapter's single-network
swap procedure. Installed blobs differ from repository blobs; reconcile the
actual deployed host scripts before packaging or deployment.

This proposal preserves the original profile when no root-owned policy exists.
It permits only the fixed C1 internal app bridge (172.30.246.0/28), reviewed
gateway and WordPress identities, exact static endpoints .2/.3, no foreign
endpoints, pinned image, gateway capabilities, exclusive outbound bridge and exact read-only proxy secret mount, and exactly one additional
read-only credential directory mount at /run/bakata-commerce-client. MariaDB
remains strictly single-network. The upstream still returns only the existing
172.20/16 endpoint; no Nginx network allowance is expanded. A stopped gateway
with its pinned configured topology does not itself block storefront startup.

The opt-in file /etc/bakata-commerce/wordpress-topology.json is root-owned
0600, regular and non-symlink, with a strict schema:
schema=bakata-c1-wordpress-topology-v1, wordpress_id, gateway_id,
gateway_image (sha256 image ID), app_network_id, outbound_network_id. Only an independently
reviewed activation transaction may create it; this PR creates no policy or
credentials, attaches no network, and does not modify a live host. The client
directory and its two files must match the PKI custody permissions.

Until a separate transaction safely recreates and reattaches the pinned C1
client with rollback and identity policy update, the production release adapter
refuses runtime swaps while the C1 policy exists. The fixed release executor checks this under its operations lock before changing the pointer, marker or journal. This is a deliberate
temporary release block, not a complete activation/release implementation.
A later transaction must coordinate the existing release executor lock,
policy transition, WordPress bind mount, network attachment, config enablement,
AS18 and A4 verification. Do not manually create the policy or attach WordPress
from this PR. Actual host scripts and host package manifest require a new
reviewed packaging step; no reuse of previously approved host package hashes.
