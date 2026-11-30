"""Single-host append-only experiment registry; no execution or budget authorization."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from .campaign_economics import report as campaign_report
from .experiment_learning import baseline_digest, day, fields, integer, review, report
from .references import ref
from .experiment_budget import replay_budget
from .experiment_evidence import preview, require_sha, validate
from .experiment_sales import aggregate, digest as sales_digest, validate_sales_history
from .product_lifecycle import replay_lifecycle, product_evaluation, hash_value

APP_ID = 0x424B4531
VERSION = 1
MAX_EVENTS = 2000
MAX_EVENT_BYTES = 32768
MAX_DB_BYTES = 96 * 1024 * 1024
ZERO = "0" * 64
SCHEMA = {
    "scope": "CREATE TABLE scope (archive_ref TEXT PRIMARY KEY, maturity_days INTEGER NOT NULL)",
    "events": "CREATE TABLE events (revision INTEGER PRIMARY KEY, payload TEXT NOT NULL, sha256 TEXT NOT NULL UNIQUE)",
    "scope_no_update": "CREATE TRIGGER scope_no_update BEFORE UPDATE ON scope BEGIN SELECT RAISE(ABORT,'immutable scope'); END",
    "scope_no_delete": "CREATE TRIGGER scope_no_delete BEFORE DELETE ON scope BEGIN SELECT RAISE(ABORT,'immutable scope'); END",
    "scope_no_insert": "CREATE TRIGGER scope_no_insert BEFORE INSERT ON scope WHEN EXISTS (SELECT 1 FROM scope) BEGIN SELECT RAISE(ABORT,'immutable scope'); END",
    "events_no_update": "CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'append only'); END",
    "events_no_delete": "CREATE TRIGGER events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'append only'); END",
    "events_no_replace": "CREATE TRIGGER events_no_replace BEFORE INSERT ON events WHEN EXISTS (SELECT 1 FROM events WHERE revision=NEW.revision OR sha256=NEW.sha256) BEGIN SELECT RAISE(ABORT,'append only'); END",
}


class Conflict(ValueError):
    """Expected global revision differs; no event appended."""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def digest(raw):
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Timezone-aware clock required")
    value = value.astimezone(timezone.utc)
    day(value.date().isoformat())
    return value


def path_of(path):
    value = os.fsdecode(os.fspath(path))
    if not value or value == ":memory:" or value.lower().startswith("file:"):
        raise ValueError("Use a private local database path")
    p = Path(value).absolute()
    if p.is_symlink():
        raise ValueError("Symlink database not permitted")
    return p


def connect(path):
    db = sqlite3.connect(path.as_uri()+"?mode=rw", uri=True, isolation_level=None, timeout=5)
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA recursive_triggers=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        limit = MAX_DB_BYTES//db.execute("PRAGMA page_size").fetchone()[0]
        if db.execute("PRAGMA page_count").fetchone()[0] > limit:
            raise ValueError("Ledger exceeds storage budget")
        if db.execute(f"PRAGMA max_page_count={limit}").fetchone()[0] > limit:
            raise ValueError("Cannot enforce ledger budget")
        return db
    except BaseException:
        db.close()
        raise


class ExperimentLedger:
    """Private SQLite ledger; actor references and clock are trusted local inputs.

    The default UTC clock is used for registration and reconciliation. Injection
    is for deterministic testing/trusted host integration, not remote callers.
    """
    @classmethod
    def initialize(cls, path, *, archive_ref, maturity_days, clock=None):
        archive_ref = ref(archive_ref)
        integer(maturity_days, 1, 90)
        p = path_of(path)
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        db = connect(p)
        try:
            db.execute("BEGIN IMMEDIATE")
            for sql in SCHEMA.values():
                db.execute(sql)
            db.execute("INSERT INTO scope VALUES (?,?)", (archive_ref, maturity_days))
            db.execute(f"PRAGMA application_id={APP_ID}")
            db.execute(f"PRAGMA user_version={VERSION}")
            db.execute("COMMIT")
        finally:
            db.close()
        # Failed initialization intentionally leaves the file for investigation.
        return cls(p, archive_ref=archive_ref, clock=clock)

    def __init__(self, path, *, archive_ref, clock=None):
        self.archive_ref = ref(archive_ref)
        self.clock = clock if clock is not None else lambda: datetime.now(timezone.utc)
        self.db = connect(path_of(path))
        try:
            self.snapshot()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self, write=False):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def _schema(self):
        if (self.db.execute("PRAGMA application_id").fetchone()[0],
                self.db.execute("PRAGMA user_version").fetchone()[0]) != (APP_ID, VERSION):
            raise ValueError("Unsupported experiment ledger")
        rows = self.db.execute("SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 20").fetchall()
        if dict(rows) != SCHEMA:
            raise ValueError("Invalid experiment ledger schema")
        scope = self.db.execute("SELECT archive_ref,maturity_days FROM scope LIMIT 2").fetchall()
        if len(scope) != 1 or scope[0][0] != self.archive_ref:
            raise ValueError("Ledger scope mismatch")
        integer(scope[0][1], 1, 90)
        return scope[0][1]

    def _replay(self, events, maturity, as_of):
        experiments, attribution, evidence = {}, set(), set()
        last = None
        for event in events:
            fields(event, ("archive_ref","maturity_days","revision","previous_sha256","at","actor_ref","kind","data"))
            if event["archive_ref"] != self.archive_ref or event["maturity_days"] != maturity:
                raise ValueError("Event scope mismatch")
            ref(event["actor_ref"])
            at = utc(datetime.fromisoformat(event["at"]))
            if event["at"] != at.isoformat() or at > as_of or (last is not None and at < last):
                raise ValueError("Invalid event chronology")
            last = at
            payload = event["data"]
            if event["kind"] in ("lifecycle-enrolled","lifecycle-transition"):
                pass  # Validated by lifecycle replay below.
            elif event["kind"] == "budget-configured":
                # Budget-specific rules are replayed below inside the same transaction.
                pass
            elif event["kind"] in ("registered", "registered-linked"):
                if event["kind"] == "registered-linked":
                    fields(payload, ("baseline","baseline_sha256","actual","evidence"))
                    validate(payload["evidence"],payload["baseline"],at)
                    payload = {k:v for k,v in payload.items() if k!="evidence"}
                fields(payload, ("baseline","baseline_sha256","actual"))
                b = payload["baseline"]
                # IC-05 revalidates exact dates, identity, campaign and hash.
                review(payload, at.date(), maturity)
                if payload["actual"] is not None or b["frozen_on"] != at.date().isoformat():
                    raise ValueError("Invalid prospective registration")
                if campaign_report(b["campaign"])["status"] != "scenario-review-ready":
                    raise ValueError("Blocked baseline cannot be registered")
                eid, aid = b["experiment_ref"], b["attribution_ref"]
                if eid in experiments or aid in attribution:
                    raise ValueError("Duplicate experiment or attribution")
                for prior in experiments.values():
                    p = prior["baseline"]
                    if p["product_ref"] == b["product_ref"] and p["starts_on"] < b["ends_on"] and b["starts_on"] < p["ends_on"]:
                        raise ValueError("Overlapping product experiments")
                experiments[eid] = payload.copy()
                attribution.add(aid)
            elif event["kind"] in ("reconciled", "reconciled-sales"):
                fields(payload, ("experiment_ref","baseline_sha256","actual","sales","sales_sha256") if event["kind"]=="reconciled-sales" else ("experiment_ref","baseline_sha256","actual"))
                eid = ref(payload["experiment_ref"])
                old = experiments.get(eid)
                if old is None or old["actual"] is not None or payload["baseline_sha256"] != old["baseline_sha256"]:
                    raise ValueError("Missing, closed or mismatched baseline")
                actual = payload["actual"]
                if event["kind"]=="reconciled-sales":
                    if sales_digest(payload["sales"])!=payload["sales_sha256"] or aggregate(payload["sales"],old["baseline"],at)!=actual:
                        raise ValueError("Sales batch or aggregate mismatch")
                if not isinstance(actual, dict) or actual.get("recorded_on") != at.date().isoformat():
                    raise ValueError("Invalid reconciliation date")
                updated = {**old,"actual":actual}
                review(updated, at.date(), maturity)
                ev = actual["evidence_ref"]
                if ev in evidence:
                    raise ValueError("Duplicate outcome evidence")
                evidence.add(ev)
                experiments[eid] = updated
            else:
                raise ValueError("Unknown experiment event")
        replay_budget(events)
        validate_sales_history(events)
        replay_lifecycle(events,self.archive_ref,maturity,as_of)
        return experiments

    def _read(self, now):
        maturity = self._schema()
        meta = self.db.execute("SELECT revision,typeof(payload),length(CAST(payload AS BLOB)) FROM events ORDER BY revision LIMIT ?",
                               (MAX_EVENTS+1,)).fetchall()
        if len(meta)>MAX_EVENTS or any(r!=i or kind!="text" or not 0<size<=MAX_EVENT_BYTES
                                      for i,(r,kind,size) in enumerate(meta,1)):
            raise ValueError("Invalid ledger capacity or revisions")
        records = self.db.execute("SELECT revision,payload,sha256 FROM events ORDER BY revision LIMIT ?",(MAX_EVENTS+1,)).fetchall()
        events, previous = [], ZERO
        for revision,raw,sha in records:
            event = json.loads(raw)
            if (canonical(event)!=raw or digest(raw)!=sha or type(event.get("revision")) is not int
                    or event["revision"]!=revision or event.get("previous_sha256")!=previous):
                raise ValueError("Experiment chain integrity failure")
            events.append(event)
            previous = sha
        return maturity, events, previous, self._replay(events,maturity,now)

    def snapshot(self):
        with self.transaction():
            now = utc(self.clock())
            maturity, events, head, experiments = self._read(now)
            return {"archive_ref":self.archive_ref,"maturity_days":maturity,"revision":len(events),
                    "head_sha256":head,"as_of":now.date().isoformat(),
                    "experiments":sorted(experiments),"events":events,"budget":replay_budget(events),
                    "sales":validate_sales_history(events),
                    "lifecycle":replay_lifecycle(events,self.archive_ref,maturity,now),
                    "evidence":{e["data"]["baseline"]["experiment_ref"]:
                        ({"status":"linked-at-registration",
                          "dossier_sha256":e["data"]["evidence"]["dossier_sha256"],
                          "evaluation_sha256":e["data"]["evidence"]["evaluation_sha256"],
                          "link_ref":e["data"]["evidence"]["link_ref"]}
                         if e["kind"]=="registered-linked" else {"status":"unlinked-review-only"})
                        for e in events if e["kind"] in ("registered","registered-linked")},
                    "spend_authorized":False,"execution_authorized":False}

    def _append(self, expected_revision, actor_ref, kind, make_payload):
        integer(expected_revision,0,MAX_EVENTS)
        ref(actor_ref)
        with self.transaction(write=True):
            now = utc(self.clock())
            maturity, events, head, experiments = self._read(now)
            if expected_revision != len(events):
                raise Conflict("Stale ledger revision")
            if len(events) >= MAX_EVENTS:
                raise ValueError("Experiment ledger capacity reached")
            payload = make_payload(now, experiments)
            event = {"archive_ref":self.archive_ref,"maturity_days":maturity,"revision":len(events)+1,
                     "previous_sha256":head,"at":now.isoformat(),"actor_ref":actor_ref,
                     "kind":kind,"data":payload}
            raw = canonical(event)
            if len(raw.encode("ascii")) > MAX_EVENT_BYTES:
                raise ValueError("Experiment event exceeds capacity")
            # Validate the exact serialized data before writing.
            self._replay(events+[json.loads(raw)],maturity,now)
            sha = digest(raw)
            self.db.execute("INSERT INTO events VALUES (?,?,?)",(len(events)+1,raw,sha))
            return {"revision":len(events)+1,"sha256":sha,
                    "spend_authorized":False,"execution_authorized":False}

    def configure_budget(self, expected_revision, *, actor_ref, policy_ref, direct_spend_minor, loss_minor, evidence_required=False, sales_required=False):
        return self._append(expected_revision,actor_ref,"budget-configured",lambda now, experiments: {
            "policy_ref":policy_ref,"direct_spend_minor":direct_spend_minor,"loss_minor":loss_minor,
            "evidence_required":evidence_required,"sales_required":sales_required})

    def register(self, expected_revision, *, actor_ref, experiment_ref, product_ref,
                 attribution_ref, starts_on, ends_on, campaign):
        def payload(now, _):
            b = {"experiment_ref":ref(experiment_ref),"product_ref":ref(product_ref),
                 "attribution_ref":ref(attribution_ref),"frozen_on":now.date().isoformat(),
                 "starts_on":starts_on,"ends_on":ends_on,"campaign":campaign}
            return {"baseline":b,"baseline_sha256":baseline_digest(b),"actual":None}
        return self._append(expected_revision,actor_ref,"registered",payload)

    def register_linked(self, expected_revision, *, actor_ref, experiment_ref, product_ref,
                        attribution_ref, starts_on, ends_on, campaign, bridge, commercial,
                        link_id, expected_dossier_sha256, failed_delivery_assumption_ref,
                        return_assumption_ref):
        require_sha(expected_dossier_sha256)
        if bridge is self.db or commercial is self.db or bridge is commercial:
            raise ValueError("Independent evidence archives required")
        def payload(now, _):
            evidence = preview(bridge,commercial,link_id,now=now)
            if evidence["dossier_sha256"] != expected_dossier_sha256:
                raise ValueError("Dossier changed since review")
            evidence.update(failed_delivery_assumption_ref=ref(failed_delivery_assumption_ref),
                            return_assumption_ref=ref(return_assumption_ref))
            b = {"experiment_ref":ref(experiment_ref),"product_ref":ref(product_ref),
                 "attribution_ref":ref(attribution_ref),"frozen_on":now.date().isoformat(),
                 "starts_on":starts_on,"ends_on":ends_on,"campaign":campaign}
            return {"baseline":b,"baseline_sha256":baseline_digest(b),"actual":None,"evidence":evidence}
        return self._append(expected_revision,actor_ref,"registered-linked",payload)

    def reconcile(self, expected_revision, *, actor_ref, experiment_ref, expected_baseline_sha256, actual):
        def payload(now, _):
            if not isinstance(actual,dict) or "recorded_on" in actual:
                raise ValueError("Recording date is assigned by ledger")
            return {"experiment_ref":ref(experiment_ref),"baseline_sha256":expected_baseline_sha256,
                    "actual":{**actual,"recorded_on":now.date().isoformat()}}
        return self._append(expected_revision,actor_ref,"reconciled",payload)

    def reconcile_sales(self, expected_revision, *, actor_ref, experiment_ref, expected_baseline_sha256,
                        batch, expected_batch_sha256):
        require_sha(expected_batch_sha256)
        def payload(now, experiments):
            eid=ref(experiment_ref)
            old=experiments.get(eid)
            if old is None or old["actual"] is not None or old["baseline_sha256"]!=expected_baseline_sha256:
                raise ValueError("Missing, closed or mismatched baseline")
            if sales_digest(batch)!=expected_batch_sha256:
                raise ValueError("Reviewed sales batch changed")
            return {"experiment_ref":eid,"baseline_sha256":expected_baseline_sha256,
                    "actual":aggregate(batch,old["baseline"],now),"sales":batch,"sales_sha256":expected_batch_sha256}
        return self._append(expected_revision,actor_ref,"reconciled-sales",payload)

    def enroll_product(self, expected_revision, *, actor_ref, product_ref, decision_ref, discovery_ref):
        return self._append(expected_revision,actor_ref,"lifecycle-enrolled",lambda now, _: {
            "product_ref":ref(product_ref),"decision_ref":ref(decision_ref),"discovery_ref":ref(discovery_ref)})

    def lifecycle_preview(self, product_ref, config):
        s=self.snapshot()
        evaluation=product_evaluation(s,config,ref(product_ref))
        return {"evaluation":evaluation,"evaluation_sha256":hash_value(evaluation)}

    def transition_product(self, expected_revision, *, actor_ref, product_ref, decision_ref, reason_ref,
                           action, config=None, expected_evaluation_sha256=None):
        return self._append(expected_revision,actor_ref,"lifecycle-transition",lambda now, _: {
            "product_ref":ref(product_ref),"decision_ref":ref(decision_ref),"reason_ref":ref(reason_ref),
            "action":action,"config":config,"evaluation_sha256":expected_evaluation_sha256})

    def learning_input(self, product_ref, *, policy_ref, min_completed):
        """All registered experiments for one product as of trusted clock, no silent truncation."""
        ref(product_ref)
        ref(policy_ref)
        integer(min_completed,2,100)
        with self.transaction():
            now = utc(self.clock())
            maturity, _, _, experiments = self._read(now)
            rows = [experiments[k] for k in sorted(experiments)
                    if experiments[k]["baseline"]["product_ref"]==product_ref]
            result = {"currency":"COP","as_of":now.date().isoformat(),"policy_ref":policy_ref,
                      "maturity_days":maturity,"min_completed":min_completed,"experiments":rows}
            report(result)  # rejects empty and >100 cohorts, validates completeness contract
            return result
