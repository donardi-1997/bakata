"""Private periodic one-shot evaluation archive. No daemon, external calls or actions."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from .experiment_ledger import ExperimentLedger, canonical, digest, path_of
from .operational_evaluation import evaluate, MAX_CONFIG_BYTES
from .experiment_learning import fields, day
from .references import ref

APP_ID=0x424B4532
MAX_RUNS=365
MAX_RESULT_BYTES=262144
MAX_DB_BYTES=128*1024*1024
SCHEMA={
    "scope":"CREATE TABLE scope (archive_ref TEXT NOT NULL, schedule_ref TEXT NOT NULL, config_sha256 TEXT NOT NULL)",
    "runs":"CREATE TABLE runs (slot TEXT PRIMARY KEY, payload TEXT NOT NULL, sha256 TEXT NOT NULL)",
    "scope_no_update":"CREATE TRIGGER scope_no_update BEFORE UPDATE ON scope BEGIN SELECT RAISE(ABORT,'immutable scope'); END",
    "scope_no_delete":"CREATE TRIGGER scope_no_delete BEFORE DELETE ON scope BEGIN SELECT RAISE(ABORT,'immutable scope'); END",
    "scope_no_insert":"CREATE TRIGGER scope_no_insert BEFORE INSERT ON scope WHEN EXISTS (SELECT 1 FROM scope) BEGIN SELECT RAISE(ABORT,'immutable scope'); END",
    "runs_no_update":"CREATE TRIGGER runs_no_update BEFORE UPDATE ON runs BEGIN SELECT RAISE(ABORT,'append only'); END",
    "runs_no_delete":"CREATE TRIGGER runs_no_delete BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT,'append only'); END",
    "runs_no_replace":"CREATE TRIGGER runs_no_replace BEFORE INSERT ON runs WHEN EXISTS (SELECT 1 FROM runs WHERE slot=NEW.slot) BEGIN SELECT RAISE(ABORT,'append only'); END",
}


def scope(archive_ref, config):
    return (ref(archive_ref),ref(config["schedule_ref"]),digest(canonical(config)))


def connect(path):
    db=sqlite3.connect(path_of(path).as_uri()+"?mode=rw",uri=True,isolation_level=None,timeout=5)
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA recursive_triggers=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        cap=MAX_DB_BYTES//db.execute("PRAGMA page_size").fetchone()[0]
        if db.execute("PRAGMA page_count").fetchone()[0]>cap or db.execute(f"PRAGMA max_page_count={cap}").fetchone()[0]>cap:
            raise ValueError("Evaluation archive storage capacity exceeded")
        return db
    except BaseException:
        db.close()
        raise


def initialize(path, archive_ref, config):
    values=scope(archive_ref,config)
    path=path_of(path)
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    os.close(fd)
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        for sql in SCHEMA.values():
            db.execute(sql)
        db.execute("INSERT INTO scope VALUES (?,?,?)",values)
        db.execute(f"PRAGMA application_id={APP_ID}")
        db.execute("PRAGMA user_version=1")
        db.execute("COMMIT")


def compare(previous,current):
    old={} if previous is None else {r["product_ref"]:r for r in previous["rows"]}
    changes=[]
    for r in current["rows"]:
        before=old.get(r["product_ref"])
        flags=set(r["risk_flags"]+r["performance_flags"]+r["evidence_gaps"])
        prior=set() if before is None else set(before["risk_flags"]+before["performance_flags"]+before["evidence_gaps"])
        if before is None or before["recommendation"]!=r["recommendation"] or flags!=prior:
            changes.append({"product_ref":r["product_ref"],"previous":None if before is None else before["recommendation"],
                            "current":r["recommendation"],"added_flags":sorted(flags-prior),"cleared_flags":sorted(prior-flags)})
    return changes


def read(db, expected_scope):
    if (db.execute("PRAGMA application_id").fetchone()[0],db.execute("PRAGMA user_version").fetchone()[0])!=(APP_ID,1):
        raise ValueError("Invalid evaluation archive identity")
    if dict(db.execute("SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 20"))!=SCHEMA:
        raise ValueError("Invalid evaluation archive schema")
    if db.execute("SELECT * FROM scope LIMIT 2").fetchall()!=[expected_scope]:
        raise ValueError("Evaluation schedule scope changed")
    meta=db.execute("SELECT slot,typeof(payload),length(CAST(payload AS BLOB)) FROM runs ORDER BY slot LIMIT ?",(MAX_RUNS+1,)).fetchall()
    if len(meta)>MAX_RUNS or any(t!="text" or not 0<n<=MAX_RESULT_BYTES for _,t,n in meta):
        raise ValueError("Invalid evaluation archive capacity")
    previous=None
    previous_sha="0"*64
    for slot,raw,sha in db.execute("SELECT slot,payload,sha256 FROM runs ORDER BY slot LIMIT ?",(MAX_RUNS+1,)):
        item=json.loads(raw)
        fields(item,("evaluation","changes","previous_sha256"))
        e=item["evaluation"]
        if (canonical(item)!=raw or digest(raw)!=sha or item["previous_sha256"]!=previous_sha
            or e["slot"]!=slot or (e["archive_ref"],e["schedule_ref"],e["config_sha256"])!=expected_scope
            or any(e[k] is not False for k in ("spend_authorized","execution_authorized","woo_mutation"))
            or day(e["as_of"])<day(slot) or item["changes"]!=compare(previous,e)):
            raise ValueError("Evaluation archive integrity failure")
        if previous is not None and (day(e["as_of"])<day(previous["as_of"]) or e["ledger_revision"]<previous["ledger_revision"] or
            (e["ledger_revision"]==previous["ledger_revision"] and e["ledger_head_sha256"]!=previous["ledger_head_sha256"])):
            raise ValueError("Evaluation chronology or ledger continuity failure")
        previous,previous_sha=e,sha
    return previous,previous_sha,len(meta)


def run_once(path, ledger, config):
    expected_scope=scope(ledger.archive_ref,config)
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        previous,head,count=read(db,expected_scope)
        result=evaluate(ledger,config)
        if result is None:
            if previous is not None:
                raise ValueError("Evaluation clock rollback")
            db.execute("COMMIT")
            return {"status":"not-due","record":None}
        if previous is not None:
            if (day(result["slot"])<day(previous["slot"]) or day(result["as_of"])<day(previous["as_of"])
                or result["ledger_revision"]<previous["ledger_revision"] or
                (result["ledger_revision"]==previous["ledger_revision"] and result["ledger_head_sha256"]!=previous["ledger_head_sha256"])):
                raise ValueError("Evaluation clock or ledger rollback")
            if result["slot"]==previous["slot"]:
                db.execute("COMMIT")
                return {"status":"already-evaluated","record":None,"last_slot":previous["slot"],
                        "last_ledger_revision":previous["ledger_revision"],"current_ledger_revision":result["ledger_revision"]}
        if count>=MAX_RUNS:
            raise ValueError("Evaluation archive capacity reached")
        record={"evaluation":result,"changes":compare(previous,result),"previous_sha256":head}
        raw=canonical(record)
        if len(raw.encode("ascii"))>MAX_RESULT_BYTES:
            raise ValueError("Evaluation result exceeds capacity")
        db.execute("INSERT INTO runs VALUES (?,?,?)",(result["slot"],raw,digest(raw)))
        db.execute("COMMIT")
        return {"status":"evaluated","record":record,"sha256":digest(raw)}


def unique_object(pairs):
    result={}
    for k,v in pairs:
        if k in result:
            raise ValueError("Duplicate configuration key")
        result[k]=v
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("initialize","run-once"))
    p.add_argument("--ledger",required=True,type=Path)
    p.add_argument("--archive-ref",required=True)
    p.add_argument("--evaluations",required=True,type=Path)
    p.add_argument("--config",required=True,type=Path)
    args=p.parse_args()
    os.umask(0o077)
    try:
        if args.ledger.resolve()==args.evaluations.resolve() or (args.evaluations.exists() and args.ledger.samefile(args.evaluations)):
            raise ValueError("Independent evaluation archive required")
        with args.config.open("rb") as f:
            raw=f.read(MAX_CONFIG_BYTES+1)
        if not 0<len(raw)<=MAX_CONFIG_BYTES:
            raise ValueError("Invalid configuration size")
        config=json.loads(raw.decode("utf-8"),object_pairs_hook=unique_object)
        with closing(ExperimentLedger(args.ledger,archive_ref=args.archive_ref)) as ledger:
            if args.command=="initialize":
                evaluate(ledger,config)
                initialize(args.evaluations,args.archive_ref,config)
                result={"status":"initialized"}
            else:
                result=run_once(args.evaluations,ledger,config)
        print(canonical(result))
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError,OSError,sqlite3.Error):
        p.exit(1,"Operational evaluation blocked: review private configuration and archive integrity.\n")


if __name__=="__main__":
    main()
