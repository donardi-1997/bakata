# C1 gateway installer (stage 1, no WordPress activation)

This is a review candidate, not an installation authorization. Run only after
exact SHA Full CI, reviewed image ID/provenance, A1/A3 approval, PKI validity
approval, resolver review, and isolated installer/rollback rehearsal. The
previous #569 CI does not validate this new SHA. No AWS or WordPress changes
are performed by plan. No image pull/build in installation.

The fixed root-owned checkout is /opt/bakata/commerce-proxy; transfer the
reviewed clean checkout and prebuilt verified image through the existing
authorized release channel. Do not substitute a tag, dirty checkout or
unreviewed image. Confirm the image's provenance separately: an immutable ID
alone does not prove it came from the approved source.

```sh
cd /opt/bakata/commerce-proxy
python3 services/commerce-proxy/install_gateway.py plan \
  --sha "$REVIEWED_SHA" --image "$REVIEWED_IMAGE_ID" --wordpress "$WP_CONTAINER"
# Only after the above review gates and certificate validity approval:
python3 services/commerce-proxy/install_gateway.py install \
  --sha "$REVIEWED_SHA" --image "$REVIEWED_IMAGE_ID" --wordpress "$WP_CONTAINER" \
  --ca-days "$APPROVED_CA_DAYS" --leaf-days "$APPROVED_LEAF_DAYS"
# Explicit rollback (retains private custody; no automatic reinstall):
python3 services/commerce-proxy/install_gateway.py rollback
```

Install creates a root-only journal, fresh PKI, environment file and unit,
verifies Compose and systemd, enables the guarded gateway, requires healthy
kernel/controller, and rechecks that WordPress topology is unchanged. On failure
it attempts scoped rollback. Existing custody/units/containers/networks and
subnet overlaps are refused. Rollback refuses changed bytes, foreign project
resources, or external endpoints. It stops only this gateway and retains PKI
and receipts in /etc/bakata-commerce. A retained journal deliberately prevents
automatic reinstall; A3 must reconcile custody and archive it explicitly.
Do not run this installer alongside manage.py or another agent's install.

Stage 2 remains a separate reviewed operation: establish persistent read-only
client mounts for the PHP group, install the reviewed Core code, attach the
existing WP container only to the approved internal app network, verify TLS
and actual provider routes, then enable BAKATA_COMMERCE_PROXY_CONFIG. Do not
recreate WordPress or edit wp-config blindly. Its restart=no and the DB
restart=no mean host recovery must be validated independently; no host reboot
is authorized by this helper. The gateway can resolve Dropi DNS once started,
but has no client attachment and does not send commercial HTTP requests.
