"""Initial legacy-to-C1 activation contract; no Docker mutation or CLI.

Unlike subsequent C1 release swaps, the original has no C1 policy or client
mount. This record binds a same-release runtime transition only. The caller
must first stage and independently verify the exact immutable release, gateway,
backup and effective application containment. Hold the shared operations lock
for all journal and inventory operations. Unknown objects are never deleted.
"""
import ipaddress
from pathlib import Path
import re

import bakata_c1_swap_journal as j

SCHEMA = "bakata-c1-initial-activation-v1"
PATH = j.JOURNAL.parent / "initial-activation.json"
PHASES = ("prepared", "candidate-recorded", "policy-installed", "verified", "committed")


def validate(row):
    j.require(type(row) is dict and set(row) == {
        "schema","transaction","phase","release","original_id","candidate_id",
        "base_ip","base_network_id","database_id","gateway_id","gateway_image",
        "app_network_id","outbound_network_id","legacy_aliases","legacy_static"
    } and row["schema"] == SCHEMA and row["phase"] in PHASES,
        "c1-initial-record-invalid")
    ids = [row[k] for k in ("transaction","original_id","base_network_id","database_id",
                           "gateway_id","app_network_id","outbound_network_id")]
    j.require(all(j.is_id(v) for v in ids) and len(set(ids)) == len(ids),
              "c1-initial-identity-invalid")
    j.require(isinstance(row["release"],str) and j.up.RELEASE_NAME.fullmatch(row["release"]),
              "c1-initial-release-invalid")
    j.require(isinstance(row["gateway_image"],str) and
              re.fullmatch(r"sha256:[0-9a-f]{64}",row["gateway_image"]),
              "c1-initial-image-invalid")
    j.require(isinstance(row["base_ip"],str),"c1-initial-address-invalid")
    address = ipaddress.IPv4Address(row["base_ip"])
    j.require(address in j.up.SUBNET and address not in
              (j.up.SUBNET.network_address,j.up.SUBNET.broadcast_address,j.up.SUBNET.network_address+1),
              "c1-initial-address-invalid")
    aliases=row["legacy_aliases"]
    j.require(type(aliases) is list and len(aliases)<=32
              and all(isinstance(v,str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,63}",v) for v in aliases)
              and aliases==sorted(set(aliases)) and type(row["legacy_static"]) is bool,
              "c1-initial-legacy-binding-invalid")
    candidate = row["candidate_id"]
    if row["phase"] == "prepared":
        j.require(candidate is None,"c1-initial-unrecorded-candidate")
    else:
        j.require(j.is_id(candidate) and candidate not in ids,"c1-initial-candidate-invalid")
    return row


def expected_policy(row):
    validate(row)
    j.require(row["candidate_id"] is not None,"c1-initial-candidate-unrecorded")
    return dict(schema="bakata-c1-wordpress-topology-v1",
                wordpress_id=row["candidate_id"],gateway_id=row["gateway_id"],
                gateway_image=row["gateway_image"],app_network_id=row["app_network_id"],
                outbound_network_id=row["outbound_network_id"])


def advance(row, phase, candidate=None):
    validate(row)
    index=PHASES.index(row["phase"])
    j.require(index+1 < len(PHASES) and PHASES[index+1]==phase,
              "c1-initial-transition-invalid")
    if phase != "candidate-recorded":
        j.require(candidate is None,"c1-initial-candidate-replacement-refused")
        candidate=row["candidate_id"]
    return validate(dict(row,phase=phase,candidate_id=candidate))


class ActivationJournal(j.Journal):
    validate_record=staticmethod(validate)

    def __init__(self,path=PATH):
        super().__init__(path)

    def custody(self):
        if self.path == PATH:
            j.Journal().custody()
        else:
            super().custody()

    def transition(self, previous, phase, candidate_id=None):
        return self._write(advance(previous,phase,candidate_id),previous)


def recovery_plan(row, *, slots, policy, pointer_release, database_id,
                  gateway_id, gateway_image, base_network_id, app_network_id,
                  outbound_network_id):
    """Pure decision. The native backend must prove profiles independently.

    Before durable commit always restore the legacy original. After commit,
    verify the C1 canonical runtime before retiring the old container.
    No release-pointer move, data restore, or gateway removal is authorized.
    """
    validate(row)
    def blocked(reason):
        return {"state":"reconciliation-required","reason":reason,"actions":[]}
    if (database_id,gateway_id,gateway_image,base_network_id,app_network_id,
        outbound_network_id) != tuple(row[k] for k in (
        "database_id","gateway_id","gateway_image","base_network_id",
        "app_network_id","outbound_network_id")):
        return blocked("infrastructure-identity-drift")
    if pointer_release != row["release"]:
        return blocked("release-pointer-drift")
    old,new=row["original_id"],row["candidate_id"]
    if type(slots) is not dict or set(slots)!=set(j.SLOTS):
        return blocked("slot-inventory-invalid")
    found=[v for v in slots.values() if v is not None]
    if any(v not in ({old,new} if new else {old}) for v in found):
        return blocked("unknown-container")
    if len(set(found))!=len(found):
        return blocked("duplicate-container")
    expected=expected_policy(row) if new else None
    if policy is not None and policy != expected:
        return blocked("foreign-policy")
    if row["phase"]=="committed":
        if slots["canonical"]!=new or slots["next"] is not None or slots["previous"] not in (None,old) or policy!=expected:
            return blocked("committed-topology-drift")
        return {"state":"verify-committed","actions":[
            {"action":"verify-c1-runtime","id":new},
            *([{"action":"retire-verified-legacy","id":old}] if slots["previous"]==old else []),
            {"action":"archive-terminal"}]}
    if old not in found or slots["next"]==old or (new and slots["previous"]==new):
        return blocked("legacy-original-missing-or-misplaced")
    if policy is not None and (slots["canonical"]!=new or slots["previous"]!=old):
        return blocked("policy-topology-conflict")
    return {"state":"rollback-required","actions":[
        *([{"action":"stop-verified-candidate","id":new}] if new in found else []),
        # Clear the exact policy only after the candidate is stopped, and
        # before deleting it. A crash after either step remains recoverable.
        *([{"action":"remove-exact-initial-policy"}] if policy is not None else []),
        *([{"action":"remove-stopped-verified-candidate","id":new}] if new in found else []),
        {"action":"restore-legacy-original","id":old},
        {"action":"verify-legacy-runtime","id":old},
        {"action":"archive-terminal"}]}
