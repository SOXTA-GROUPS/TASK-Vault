"""TASK Vault — local SQLite snapshot, verification, and recovery."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import time

DB_NAME = "snapshot.sqlite"
MANIFEST = "manifest.json"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
DIGEST = re.compile(r"[0-9a-f]{64}")
FIELDS = {"format","created_utc","filename","size_bytes","sha256"}


class VaultError(ValueError):
    pass


def validate_name(name):
    if not NAME.fullmatch(name):
        raise VaultError("backup name must have 1–64 letters, digits, dots, hyphens or underscores")


def regular(path):
    if path.is_symlink() or not path.is_file():
        raise VaultError(f"expected regular file: {path}")
    return path


def bundle_directory(path):
    if path.is_symlink() or not path.is_dir():
        raise VaultError(f"expected backup directory: {path}")
    return path


def file_digest(path):
    digest = hashlib.sha256()
    size = 0
    with regular(path).open("rb") as file:
        while chunk := file.read(1024*1024):
            digest.update(chunk)
            size += len(chunk)
    return size,digest.hexdigest()


def read_only(path, immutable=False):
    # URI encoding via as_uri prevents path query injection and accidental creation.
    return sqlite3.connect(path.resolve().as_uri()+"?mode=ro"+("&immutable=1" if immutable else ""),
                           uri=True, timeout=5)


def integrity(path):
    with closing(read_only(regular(path),immutable=True)) as conn:
        result=conn.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise VaultError("SQLite integrity check failed")


def sync_file(path):
    with path.open("rb") as file:
        os.fsync(file.fileno())


def strict_object(pairs):
    obj={}
    for key,value in pairs:
        if key in obj:
            raise VaultError("duplicate manifest key")
        obj[key]=value
    return obj


def read_manifest(bundle):
    with regular(bundle_directory(bundle)/MANIFEST).open("rb") as file:
        data=file.read(16385)
    if len(data)>16384:
        raise VaultError("manifest too large")
    doc=json.loads(data,object_pairs_hook=strict_object)
    if (not isinstance(doc,dict) or set(doc)!=FIELDS or doc["format"]!="task-vault/1" or
        doc["filename"]!=DB_NAME or type(doc["size_bytes"]) is not int or doc["size_bytes"]<=0 or
        not isinstance(doc["sha256"],str) or not DIGEST.fullmatch(doc["sha256"]) or
        not isinstance(doc["created_utc"],str)):
        raise VaultError("invalid manifest")
    try:
        date=datetime.fromisoformat(doc["created_utc"])
        if date.tzinfo is None:
            raise ValueError
    except ValueError:
        raise VaultError("invalid manifest timestamp") from None
    return doc


def compare_manifest(doc, size, digest):
    if doc["size_bytes"]!=size or not hmac.compare_digest(doc["sha256"],digest):
        raise VaultError("backup size or SHA-256 mismatch")


def verify(bundle):
    doc=read_manifest(bundle)
    path=regular(bundle/DB_NAME)
    compare_manifest(doc,*file_digest(path))
    integrity(path)
    return dict(doc, verified=True)


def backup(source, root, name):
    validate_name(name)
    source=regular(source)
    root.mkdir(parents=True,exist_ok=True)
    if root.is_symlink():
        raise VaultError("backup root must not be a symlink")
    bundle=root/name
    # Reserve name atomically. Existing directories and files are never overwritten.
    bundle.mkdir(mode=0o700)
    published=False
    try:
        staging=bundle/".snapshot.tmp"
        # Source stays read-only. SQLite backup includes committed WAL content.
        with closing(read_only(source)) as original, closing(sqlite3.connect(staging,timeout=5)) as copy:
            deadline=time.monotonic()+30
            def progress(status, remaining, total):
                if time.monotonic()>deadline:
                    raise VaultError("snapshot exceeded 30-second backup deadline")
            original.backup(copy,pages=256,sleep=0.05,progress=progress)
            copy.execute("PRAGMA journal_mode=DELETE")
        integrity(staging)
        size,digest=file_digest(staging)
        sync_file(staging)
        staging.rename(bundle/DB_NAME)
        doc={"format":"task-vault/1","created_utc":datetime.now(timezone.utc).isoformat(),
             "filename":DB_NAME,"size_bytes":size,"sha256":digest}
        tmp=bundle/".manifest.tmp"
        with tmp.open("x",encoding="utf-8") as file:
            json.dump(doc,file,indent=2,sort_keys=True)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        tmp.rename(bundle/MANIFEST)
        published=True
        return {"backup":str(bundle.resolve()),**doc,"verified":True}
    finally:
        if not published:
            shutil.rmtree(bundle)


def ensure_restore_destination(destination):
    for suffix in ("","-wal","-shm","-journal"):
        target=Path(str(destination)+suffix)
        if target.exists() or target.is_symlink():
            raise VaultError("restore destination already exists or has SQLite sidecar files")


def restore(bundle,destination):
    doc=read_manifest(bundle)
    ensure_restore_destination(destination)
    if not destination.parent.is_dir():
        raise VaultError("restore destination parent must already exist")
    fd,name=tempfile.mkstemp(prefix=".vault-restore-",suffix=".sqlite",dir=destination.parent)
    stage=Path(name)
    try:
        digest=hashlib.sha256()
        size=0
        with os.fdopen(fd,"wb") as out, regular(bundle/DB_NAME).open("rb") as original:
            while chunk := original.read(1024*1024):
                out.write(chunk)
                digest.update(chunk)
                size+=len(chunk)
            out.flush()
            os.fsync(out.fileno())
        compare_manifest(doc,size,digest.hexdigest())
        integrity(stage)
        # Hard-link atomically creates a new destination, failing if already present.
        # Source and destination are on the same volume; no unsafe fallback.
        ensure_restore_destination(destination)
        os.link(stage,destination)
        return {"restored":str(destination.resolve()),"verified":True,"sha256":digest.hexdigest()}
    finally:
        stage.unlink(missing_ok=True)


def listing(root):
    bundle_directory(root)
    result=[]
    for path in sorted(root.iterdir()):
        if path.is_dir() and not path.is_symlink() and NAME.fullmatch(path.name):
            try:
                doc=read_manifest(path)
                result.append({"name":path.name,"created_utc":doc["created_utc"],"size_bytes":doc["size_bytes"],
                               "status":"manifest present; run verify"})
            except (ValueError,OSError):
                result.append({"name":path.name,"status":"incomplete or invalid manifest"})
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    create=sub.add_parser("backup")
    create.add_argument("source",type=Path)
    create.add_argument("root",type=Path)
    create.add_argument("name")
    check=sub.add_parser("verify")
    check.add_argument("bundle",type=Path)
    recover=sub.add_parser("restore")
    recover.add_argument("bundle",type=Path)
    recover.add_argument("destination",type=Path)
    items=sub.add_parser("list")
    items.add_argument("root",type=Path)
    args=parser.parse_args(argv)
    try:
        if args.command=="backup":
            result=backup(args.source,args.root,args.name)
        elif args.command=="verify":
            result=verify(args.bundle)
        elif args.command=="restore":
            result=restore(args.bundle,args.destination)
        else:
            result=listing(args.root)
        print(json.dumps(result,indent=2))
        return 0
    except (OSError,ValueError,sqlite3.Error,RecursionError) as error:
        print(f"error: {error}",file=sys.stderr)
        return 2


if __name__=="__main__":
    sys.exit(main())
