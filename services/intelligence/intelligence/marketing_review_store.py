"""Private reviewed marketing input archive and file-free publication workflow."""
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import stat

from .experiment_ledger import ExperimentLedger, canonical, digest, path_of
from .experiment_learning import integer
from .marketing_attribution import _object, _constant, _record
from .marketing_center import export, MAX_CONFIG_BYTES
from .marketing_publish import publish
from .references import ref

APP_ID=0x424B4D31
MAX_REVIEWS=32
MAX_RECORD_BYTES=MAX_CONFIG_BYTES+4096
MAX_DB_BYTES=80*1024*1024
ZERO="0"*64
SCHEMA={
    "scope":"CREATE TABLE scope (archive_ref TEXT NOT NULL, experiment_ref TEXT NOT NULL)",
    "reviews":"CREATE TABLE reviews (revision INTEGER PRIMARY KEY, payload TEXT NOT NULL, sha256 TEXT NOT NULL UNIQUE)",
    "scope_no_update":"CREATE TRIGGER scope_no_update BEFORE UPDATE ON scope BEGIN SELECT RAISE(ABORT,'immutable scope'); END",
    "scope_no_delete":"CREATE TRIGGER scope_no_delete BEFORE DELETE ON scope BEGIN SELECT RAISE(ABORT,'immutable scope'); END",
    "scope_no_insert":"CREATE TRIGGER scope_no_insert BEFORE INSERT ON scope WHEN EXISTS (SELECT 1 FROM scope) BEGIN SELECT RAISE(ABORT,'immutable scope'); END",
    "reviews_no_update":"CREATE TRIGGER reviews_no_update BEFORE UPDATE ON reviews BEGIN SELECT RAISE(ABORT,'immutable review'); END",
    "reviews_no_delete":"CREATE TRIGGER reviews_no_delete BEFORE DELETE ON reviews BEGIN SELECT RAISE(ABORT,'immutable review'); END",
    "reviews_no_replace":"CREATE TRIGGER reviews_no_replace BEFORE INSERT ON reviews WHEN EXISTS (SELECT 1 FROM reviews WHERE revision=NEW.revision OR sha256=NEW.sha256) BEGIN SELECT RAISE(ABORT,'immutable review'); END",
}


def _private_directory(path):
    """Require a service-owned 0700-or-stricter directory for mutable state."""
    s=path.lstat()
    if (not stat.S_ISDIR(s.st_mode) or s.st_uid!=os.geteuid()
            or stat.S_IMODE(s.st_mode)&0o077):
        raise ValueError("Review database directory must be private and service-owned")


def _private_file(path):
    _private_directory(path.parent)
    s=path.lstat()
    if (not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid()
            or stat.S_IMODE(s.st_mode)!=0o600 or s.st_nlink!=1):
        raise ValueError("Review database must be a private owned regular file")


def _connect(path):
    _private_file(path)
    db=sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,isolation_level=None,timeout=5)
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA recursive_triggers=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        limit=MAX_DB_BYTES//db.execute("PRAGMA page_size").fetchone()[0]
        if db.execute("PRAGMA page_count").fetchone()[0]>limit or db.execute(
                f"PRAGMA max_page_count={limit}").fetchone()[0]>limit:
            raise ValueError("Review store exceeds capacity")
        if db.execute("PRAGMA journal_mode").fetchone()[0]!="delete":
            raise ValueError("Unexpected review journal mode")
        return db
    except BaseException:
        db.close()
        raise


class ReviewStore:
    """Single experiment, append-only, private local review records.

    Trusted host producers submit Python objects, never browser uploads.
    Reviewer refs are assertions, not authenticated human identities.
    """
    @classmethod
    def initialize(cls,path,*,archive_ref,experiment_ref):
        scope=(ref(archive_ref),ref(experiment_ref))
        path=path_of(path)
        _private_directory(path.parent)
        fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,"O_NOFOLLOW",0)|
                   getattr(os,"O_CLOEXEC",0),0o600)
        identity=os.fstat(fd)
        os.close(fd)
        try:
            with closing(_connect(path)) as db:
                db.execute("BEGIN IMMEDIATE")
                for sql in SCHEMA.values():
                    db.execute(sql)
                db.execute("INSERT INTO scope VALUES (?,?)",scope)
                db.execute(f"PRAGMA application_id={APP_ID}")
                db.execute("PRAGMA user_version=1")
                db.execute("COMMIT")
            return cls(path,archive_ref=archive_ref,experiment_ref=experiment_ref)
        except BaseException:
            # Only remove the inode exclusively created above; never clean up a
            # replacement path or a database that existed before this call.
            try:
                current=path.lstat()
                if (stat.S_ISREG(current.st_mode) and current.st_dev==identity.st_dev
                        and current.st_ino==identity.st_ino):
                    path.unlink()
            except OSError:
                # Preserve the initialization failure; a read-only or failing
                # filesystem may prevent best-effort removal.
                pass
            raise

    def __init__(self,path,*,archive_ref,experiment_ref):
        self.path=path_of(path)
        self.scope=(ref(archive_ref),ref(experiment_ref))
        self.db=_connect(self.path)
        try:
            self.latest()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    @contextmanager
    def transaction(self,write=False):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def _read(self):
        if (self.db.execute("PRAGMA application_id").fetchone()[0],
                self.db.execute("PRAGMA user_version").fetchone()[0])!=(APP_ID,1):
            raise ValueError("Invalid marketing review store identity")
        if dict(self.db.execute("SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 20"))!=SCHEMA:
            raise ValueError("Invalid review store schema")
        if self.db.execute("SELECT * FROM scope LIMIT 2").fetchall()!=[self.scope]:
            raise ValueError("Review scope mismatch")
        meta=self.db.execute("SELECT revision,typeof(payload),length(CAST(payload AS BLOB)) FROM reviews ORDER BY revision LIMIT ?",
                             (MAX_REVIEWS+1,)).fetchall()
        if len(meta)>MAX_REVIEWS or any(r!=i or t!="text" or not 0<n<=MAX_RECORD_BYTES
                                      for i,(r,t,n) in enumerate(meta,1)):
            raise ValueError("Invalid review store capacity")
        previous,head=None,ZERO
        for rev,raw,sha in self.db.execute("SELECT revision,payload,sha256 FROM reviews ORDER BY revision LIMIT ?",
                                           (MAX_REVIEWS+1,)):
            item=json.loads(raw,object_pairs_hook=_object,parse_constant=_constant)
            _record(item,{"revision","previous_sha256","reviewer_ref","config","config_sha256"})
            config=item["config"]
            _record(config,{"metrics_batch","attribution","policy"})
            ref(item["reviewer_ref"])
            if (type(item["revision"]) is not int or item["revision"]!=rev or canonical(item)!=raw
                    or digest(raw)!=sha or item["previous_sha256"]!=head
                    or digest(canonical(config))!=item["config_sha256"]
                    or config["attribution"]["archive_ref"]!=self.scope[0]
                    or config["metrics_batch"]["manifest"]["experiment_ref"]!=self.scope[1]):
                raise ValueError("Review archive integrity failure")
            previous,head=item,sha
        return previous,head

    def latest(self):
        with self.transaction():
            item,_=self._read()
            return item

    def _config(self,ledger,metrics_batch,attribution,policy):
        if not isinstance(ledger,ExperimentLedger) or ledger.archive_ref!=self.scope[0]:
            raise ValueError("Matching verified ledger required")
        raw=canonical(dict(metrics_batch=metrics_batch,attribution=attribution,policy=policy))
        if len(raw.encode("ascii"))>MAX_CONFIG_BYTES:
            raise ValueError("Review input exceeds capacity")
        # Use detached, exact serialized values for validation and persistence.
        return raw,json.loads(raw,object_pairs_hook=_object,parse_constant=_constant)

    def _preview(self,ledger,config,raw,revision,head):
        view=export(ledger,**config)
        if (view["archive_ref"],view["experiment_ref"])!=self.scope:
            raise ValueError("Reviewed experiment scope mismatch")
        candidate=dict(schema="bakata-marketing-review-preview-v1",
                       review_revision=revision,review_head_sha256=head,
                       config_sha256=digest(raw),projection=view)
        return {**candidate,"preview_sha256":digest(canonical(candidate)),
                "review_authorized":False}

    def preview(self,ledger,*,metrics_batch,attribution,policy):
        """Read-only candidate; hash binds exact evidence, ledger and review head.

        Neither the digest nor this method authenticates a reviewer. Keep this
        result in the trusted service; no browser endpoint is provided.
        """
        raw,config=self._config(ledger,metrics_batch,attribution,policy)
        with self.transaction():
            previous,head=self._read()
            rev=previous["revision"] if previous else 0
            return self._preview(ledger,config,raw,rev,head)

    def accept_preview(self,ledger,expected_revision,*,metrics_batch,attribution,
                       policy,reviewer_ref,preview_sha256):
        """Trusted caller only; independently authenticate and authorize first."""
        if (type(preview_sha256) is not str or len(preview_sha256)!=64
                or any(c not in "0123456789abcdef" for c in preview_sha256)):
            raise ValueError("Invalid preview digest")
        return self._accept(ledger,expected_revision,metrics_batch=metrics_batch,
                            attribution=attribution,policy=policy,
                            reviewer_ref=reviewer_ref,preview_sha256=preview_sha256)

    def accept(self,ledger,expected_revision,*,metrics_batch,attribution,policy,reviewer_ref):
        """Existing trusted-producer path; not for a human review interface."""
        return self._accept(ledger,expected_revision,metrics_batch=metrics_batch,
                            attribution=attribution,policy=policy,
                            reviewer_ref=reviewer_ref,preview_sha256=None)

    def _accept(self,ledger,expected_revision,*,metrics_batch,attribution,policy,
                reviewer_ref,preview_sha256):
        integer(expected_revision,0,MAX_REVIEWS)
        ref(reviewer_ref)
        raw,config=self._config(ledger,metrics_batch,attribution,policy)
        with self.transaction(write=True):
            previous,head=self._read()
            rev=previous["revision"] if previous else 0
            if expected_revision!=rev:
                raise ValueError("Stale review revision")
            candidate=self._preview(ledger,config,raw,rev,head)
            if preview_sha256 is not None and candidate["preview_sha256"]!=preview_sha256:
                raise ValueError("Review preview changed")
            sha=candidate["config_sha256"]
            if previous and previous["config_sha256"]==sha and previous["reviewer_ref"]==reviewer_ref:
                return {"status":"already-reviewed","revision":rev,"config_sha256":sha}
            if rev>=MAX_REVIEWS:
                raise ValueError("Review history capacity reached")
            item=dict(revision=rev+1,previous_sha256=head,reviewer_ref=reviewer_ref,
                      config=config,config_sha256=sha)
            encoded=canonical(item)
            if len(encoded.encode("ascii"))>MAX_RECORD_BYTES:
                raise ValueError("Review record exceeds capacity")
            self.db.execute("INSERT INTO reviews VALUES (?,?,?)",(rev+1,encoded,digest(encoded)))
            return {"status":"reviewed","revision":rev+1,"config_sha256":sha}


def refresh(store,ledger,directory):
    """Generate the existing atomic private view directly from accepted records."""
    if not isinstance(store,ReviewStore) or not isinstance(ledger,ExperimentLedger):
        raise ValueError("Verified private sources required")
    if ledger.archive_ref!=store.scope[0]:
        raise ValueError("Review/ledger scope mismatch")
    directory=Path(directory).resolve(strict=True)
    ledger_path=Path(ledger.db.execute("PRAGMA database_list").fetchone()[2]).resolve(strict=True)
    for path in (store.path.resolve(strict=True),ledger_path):
        if path==directory or directory in path.parents:
            raise ValueError("Private source cannot be mounted into WordPress")
    # Hold a read transaction during publication, preventing concurrent review
    # commits. Ledger validation still pins the exact reviewed revision.
    with store.transaction():
        record,_=store._read()
        if record is None:
            raise ValueError("No accepted marketing review")
        result=publish(ledger,record["config"],directory)
        return {**result,"review_revision":record["revision"],"config_sha256":record["config_sha256"]}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("initialize","refresh"))
    p.add_argument("--reviews",required=True,type=Path)
    p.add_argument("--archive-ref",required=True)
    p.add_argument("--experiment-ref",required=True)
    p.add_argument("--ledger",type=Path)
    p.add_argument("--directory",type=Path)
    args=p.parse_args()
    os.umask(0o077)
    try:
        scope=dict(archive_ref=args.archive_ref,experiment_ref=args.experiment_ref)
        if args.command=="initialize":
            if args.ledger is not None or args.directory is not None:
                raise ValueError("Initialize only the empty private store")
            with closing(ReviewStore.initialize(args.reviews,**scope)):
                result={"status":"initialized"}
        else:
            if args.ledger is None or args.directory is None:
                raise ValueError("Ledger and view directory required")
            with closing(ReviewStore(args.reviews,**scope)) as store, closing(
                    ExperimentLedger(args.ledger,archive_ref=args.archive_ref)) as ledger:
                result=refresh(store,ledger,args.directory)
        print(canonical(result))
    except Exception:
        p.exit(1,"Marketing review workflow blocked; inspect private state and current review.\n")


if __name__=="__main__":
    main()
