"""Offline recovery assurance lab. Only the fixed synthetic fixture schema is supported."""
from __future__ import annotations

import argparse
import hashlib
import json
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import stat
import sys
from typing import Any

ARTIFACTS = ("fixture.json", "index.json", "readings.sqlite3")
MANIFEST = "manifest.json"
MARKER = {"schema": 1, "kind": "synthetic-weather-fixture"}
IDENT = re.compile(r"lab-[a-z][a-z0-9-]{0,39}\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
MAX_FILE = 4 * 1024 * 1024
MAX_ROWS = 1000
MAX_TICK = 1_000_000


class LabError(ValueError):
    """Invalid operation or untrusted evidence."""


class EvidenceError(LabError):
    """Integrity, identity or consistency failure."""


def require(ok: bool, reason: str, cls=LabError) -> None:
    if not ok:
        raise cls(reason)


def integer(value: Any, low: int, high: int, field: str) -> int:
    require(type(value) is int and low <= value <= high, f"invalid {field}")
    return value


def identifier(value: Any, field: str) -> str:
    require(isinstance(value, str) and IDENT.fullmatch(value) is not None, f"invalid {field}")
    return value


def pin_value(value: Any) -> str:
    require(isinstance(value, str) and HEX.fullmatch(value) is not None, "invalid SHA-256 pin")
    return value


def canonical(obj: Any) -> bytes:
    return (json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def strict_pairs(pairs: list[tuple[str, Any]]) -> dict:
    obj = {}
    for key, value in pairs:
        require(key not in obj, "duplicate JSON key")
        obj[key] = value
    return obj


def parse_json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=strict_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(LabError("invalid JSON constant")))
    except (UnicodeDecodeError, ValueError, RecursionError) as err:
        raise LabError("invalid JSON evidence") from err


def read_json(path: Path) -> Any:
    return parse_json(file_bytes(path))


def assert_no_links(path: Path) -> Path:
    # Refuse path traversal, symlink parents and symlink endpoints. The lab assumes
    # exclusive access to its local directories; not a defense against a concurrent writer.
    require(".." not in path.parts, "parent traversal refused")
    path = path.absolute()
    for item in [*reversed(path.parents), path]:
        try:
            st = item.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(st.st_mode), "symbolic link refused")
    return path


def directory(path: Path) -> Path:
    path = assert_no_links(Path(path))
    require(path.is_dir(), "artifact directory not found")
    return path


def inventory(root: Path, expected: set[str]) -> None:
    actual = {p.name for p in root.iterdir()}
    require(actual == expected, "missing or unexpected artifact", EvidenceError)
    for name in actual:
        st = (root / name).lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1,
                "artifact must be a single-link regular file", EvidenceError)
        require(0 < st.st_size <= MAX_FILE, "artifact outside size limit", EvidenceError)


def file_bytes(path: Path) -> bytes:
    path = assert_no_links(path)
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "unsafe artifact")
    with path.open("rb") as f:
        raw = f.read(MAX_FILE + 1)
    require(0 < len(raw) <= MAX_FILE, "artifact outside size limit")
    return raw


def exclusive_write(path: Path, data: bytes) -> None:
    with path.open("xb") as f:
        f.write(data)


def new_directory(path: Path, *separate_from: Path) -> Path:
    path = assert_no_links(Path(path))
    require(path.parent.is_dir(), "destination parent must already exist")
    for other in separate_from:
        require(path != other and other not in path.parents and path not in other.parents,
                "source and destination must be separate")
    require(not path.exists(), "destination must not exist")
    path.mkdir(mode=0o700)
    return path


def db_rows(path: Path) -> list[list[Any]]:
    # SQLite opens read-only without sidecars via immutable URI: the supported source
    # is a quiescent, generated fixture, never a live application database.
    file_bytes(path)
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                    "SQLite integrity check failed", EvidenceError)
            schema = db.execute(
                "SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            require(schema == [("table", "readings")], "unexpected SQLite schema", EvidenceError)
            cols = db.execute("PRAGMA table_info(readings)").fetchall()
            require([(x[1], x[2]) for x in cols] ==
                    [("id", "INTEGER"), ("station", "TEXT"), ("tick", "INTEGER"), ("milli_c", "INTEGER")],
                    "unexpected SQLite columns", EvidenceError)
            count = db.execute("SELECT count(*) FROM readings").fetchone()[0]
            require(1 <= count <= MAX_ROWS, "invalid logical row count", EvidenceError)
            rows = [list(x) for x in db.execute("SELECT id,station,tick,milli_c FROM readings ORDER BY id")]
    except sqlite3.Error as err:
        raise EvidenceError("SQLite cannot be read") from err
    for i, row in enumerate(rows, 1):
        require(type(row[0]) is int and row[0] == i, "unexpected logical identity", EvidenceError)
        require(row[1] == ("lab-north" if i % 2 else "lab-south"), "unexpected fixture station", EvidenceError)
        integer(row[2], 0, MAX_TICK, "fixture tick")
        integer(row[3], -50_000, 70_000, "fixture reading")
        if i > 1:
            require(row[2] == rows[i - 2][2] + 1, "fixture ticks are not contiguous", EvidenceError)
    return rows


def assess_fixture(root: Path) -> dict:
    require(file_bytes(root / "fixture.json") == canonical(MARKER), "not the synthetic lab fixture", EvidenceError)
    rows = db_rows(root / "readings.sqlite3")
    require(file_bytes(root / "index.json") == canonical({"schema": 1, "rows": rows}),
            "index / database reconciliation failed", EvidenceError)
    return {"row_count": len(rows), "rows_sha256": digest(canonical(rows)), "data_through": rows[-1][2]}


def seed(out: Path, through: int, count: int) -> dict:
    integer(through, 0, MAX_TICK, "data-through tick")
    integer(count, 1, MAX_ROWS, "fixture count")
    require(through >= count - 1, "fixture starts before tick zero")
    out = new_directory(Path(out))
    rows = [[i, "lab-north" if i % 2 else "lab-south", through - count + i, 15000 + i * 125]
            for i in range(1, count + 1)]
    exclusive_write(out / "fixture.json", canonical(MARKER))
    exclusive_write(out / "index.json", canonical({"schema": 1, "rows": rows}))
    # New database only; fixture remains in DELETE journal mode and is closed
    # before capture. Never handles live database or WAL application state.
    with closing(sqlite3.connect(out / "readings.sqlite3")) as db:
        db.execute("CREATE TABLE readings(id INTEGER PRIMARY KEY, station TEXT NOT NULL, tick INTEGER NOT NULL, milli_c INTEGER NOT NULL)")
        db.executemany("INSERT INTO readings VALUES(?,?,?,?)", rows)
        db.commit()
    inventory(out, set(ARTIFACTS))
    return {"result": "SEEDED", "logical": assess_fixture(out)}


def sqlite_backup(source: Path, destination: Path) -> None:
    # Actual SQLite backup API into a fresh isolated file, not raw live DB copy.
    require(not destination.exists(), "backup destination already exists")
    src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    dst = sqlite3.connect(destination)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def artifact_receipt(root: Path, name: str) -> dict:
    raw = file_bytes(root / name)
    return {"name": name, "size": len(raw), "sha256": digest(raw)}


def capture(source: Path, out: Path, snapshot_id: str, at: int) -> dict:
    source = directory(source)
    inventory(source, set(ARTIFACTS))
    identifier(snapshot_id, "snapshot ID")
    integer(at, 0, MAX_TICK, "capture tick")
    original = assess_fixture(source)
    require(original["data_through"] <= at, "snapshot cannot predate data")
    out = new_directory(out, source)
    for name in ("fixture.json", "index.json"):
        exclusive_write(out / name, file_bytes(source / name))
    sqlite_backup(source / "readings.sqlite3", out / "readings.sqlite3")
    inventory(out, set(ARTIFACTS))
    require(assess_fixture(out) == original, "backup logical evidence changed", EvidenceError)
    manifest = {"schema": 1, "snapshot_id": snapshot_id, "captured_at": at,
                "logical": original, "artifacts": [artifact_receipt(out, n) for n in ARTIFACTS]}
    raw = canonical(manifest)
    exclusive_write(out / MANIFEST, raw)
    pin = digest(raw)
    verify(out, pin)
    return {"result": "CAPTURED", "snapshot_id": snapshot_id, "manifest_pin": pin,
            "logical": original}


def validate_manifest(obj: Any) -> dict:
    require(isinstance(obj, dict) and set(obj) == {"schema", "snapshot_id", "captured_at", "logical", "artifacts"},
            "unexpected manifest fields")
    require(type(obj["schema"]) is int and obj["schema"] == 1, "unsupported manifest")
    identifier(obj["snapshot_id"], "snapshot ID")
    integer(obj["captured_at"], 0, MAX_TICK, "capture tick")
    logical = obj["logical"]
    require(isinstance(logical, dict) and set(logical) == {"row_count", "rows_sha256", "data_through"},
            "invalid logical receipt")
    integer(logical["row_count"], 1, MAX_ROWS, "row count")
    pin_value(logical["rows_sha256"])
    integer(logical["data_through"], 0, obj["captured_at"], "data-through tick")
    items = obj["artifacts"]
    require(isinstance(items, list) and len(items) == len(ARTIFACTS), "incomplete manifest")
    for receipt, name in zip(items, ARTIFACTS):
        require(isinstance(receipt, dict) and set(receipt) == {"name", "size", "sha256"} and receipt["name"] == name,
                "unknown, duplicate or unsafe artifact name")
        integer(receipt["size"], 1, MAX_FILE, "artifact size")
        pin_value(receipt["sha256"])
    return obj


def verify(root: Path, expected_pin: str) -> dict:
    root = directory(root)
    pin_value(expected_pin)
    inventory(root, set(ARTIFACTS) | {MANIFEST})
    raw = file_bytes(root / MANIFEST)
    require(digest(raw) == expected_pin, "manifest pin mismatch", EvidenceError)
    manifest = validate_manifest(parse_json(raw))
    require(raw == canonical(manifest), "manifest is not canonical", EvidenceError)
    require(manifest["artifacts"] == [artifact_receipt(root, n) for n in ARTIFACTS],
            "artifact size or digest mismatch", EvidenceError)
    require(assess_fixture(root) == manifest["logical"], "logical recovery evidence mismatch", EvidenceError)
    return {"result": "VERIFIED", "snapshot_id": manifest["snapshot_id"],
            "manifest_pin": expected_pin, "captured_at": manifest["captured_at"],
            "logical": manifest["logical"], "artifact_count": len(ARTIFACTS)}


def replicate(source: Path, out: Path, expected_pin: str) -> dict:
    source = directory(source)
    proof = verify(source, expected_pin)
    out = new_directory(Path(out), source)
    # Copy including the pinned manifest; re-read independently at destination.
    for name in (*ARTIFACTS, MANIFEST):
        exclusive_write(out / name, file_bytes(source / name))
    require(verify(out, expected_pin) == proof, "independent replica readback differs", EvidenceError)
    return {**proof, "result": "REPLICA_VERIFIED"}


def restore(replica: Path, out: Path, expected_pin: str, *, incident: int,
            started: int, finished: int, max_rpo: int, max_rto: int) -> dict:
    replica = directory(replica)
    baseline = verify(replica, expected_pin)
    integer(incident, baseline["captured_at"], MAX_TICK, "incident tick")
    integer(started, incident, MAX_TICK, "restore start tick")
    integer(finished, started, MAX_TICK, "restore finish tick")
    integer(max_rpo, 0, MAX_TICK, "RPO objective")
    integer(max_rto, 0, MAX_TICK, "RTO objective")
    out = new_directory(out, replica)
    for name in (*ARTIFACTS, MANIFEST):
        exclusive_write(out / name, file_bytes(replica / name))
    restored = verify(out, expected_pin)
    require(restored == baseline, "restored logical evidence differs", EvidenceError)
    # Objectives are *logical fixture ticks*, not production timing measurements.
    rpo = incident - restored["logical"]["data_through"]
    rto = finished - incident
    breaches = [name for name, actual, objective in (("RPO", rpo, max_rpo), ("RTO", rto, max_rto))
                if actual > objective]
    return {"result": "HOLD" if breaches else "RECOVERY_VERIFIED",
            "restore_verified": True, "ready_for_independent_review": not breaches,
            "production_authorized": False, "manifest_pin": expected_pin,
            "logical": restored["logical"], "artifact_count": restored["artifact_count"],
            "synthetic_timing": {"incident": incident, "started": started, "finished": finished,
                                 "rpo": rpo, "rto": rto, "max_rpo": max_rpo, "max_rto": max_rto,
                                 "breaches": breaches}}


def retention_plan(catalog: Any, as_of: int, keep_verified: int, max_age: int) -> dict:
    """Review-only classification of synthetic catalog claims. Never touches storage."""
    integer(as_of, 0, MAX_TICK, "review tick")
    integer(keep_verified, 1, 100, "minimum verified copies")
    integer(max_age, 0, MAX_TICK, "age threshold")
    require(isinstance(catalog, list) and 0 < len(catalog) <= 1000, "invalid catalog")
    ids, pins = set(), set()
    for item in catalog:
        require(isinstance(item, dict) and set(item) == {
            "snapshot_id", "captured_at", "manifest_pin", "replica_verified", "restore_verified", "hold"
        }, "invalid catalog entry")
        identifier(item["snapshot_id"], "snapshot ID")
        integer(item["captured_at"], 0, as_of, "capture tick")
        pin_value(item["manifest_pin"])
        require(item["snapshot_id"] not in ids and item["manifest_pin"] not in pins,
                "duplicate catalog identity or pin")
        ids.add(item["snapshot_id"])
        pins.add(item["manifest_pin"])
        require(all(type(item[k]) is bool for k in ("replica_verified", "restore_verified", "hold")),
                "invalid evidence flag")
        require(not item["restore_verified"] or item["replica_verified"], "inconsistent recovery claim")
    sorted_items = sorted(catalog, key=lambda item: (-item["captured_at"], item["snapshot_id"]))
    qualified = [x for x in sorted_items if x["restore_verified"] and x["replica_verified"]]
    protected = {x["snapshot_id"] for x in qualified[:keep_verified]}
    result = []
    for item in sorted_items:
        if item["hold"]:
            decision = "KEEP_EXPLICIT_HOLD"
        elif not item["restore_verified"] or not item["replica_verified"]:
            decision = "KEEP_EVIDENCE_INCOMPLETE"
        elif item["snapshot_id"] in protected:
            decision = "KEEP_MINIMUM_VERIFIED"
        elif as_of - item["captured_at"] <= max_age:
            decision = "KEEP_RECENT"
        else:
            decision = "REVIEW_CANDIDATE_ONLY"
        result.append({"snapshot_id": item["snapshot_id"], "decision": decision})
    return {"result": "PREVIEW_ONLY", "claims_independently_verified": False,
            "deletion_authorized": False, "minimum_verified": keep_verified,
            "decisions": result}


def cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    s = p.add_subparsers(dest="command", required=True)
    q = s.add_parser("seed")
    q.add_argument("out", type=Path)
    q.add_argument("--through", type=int, required=True)
    q.add_argument("--count", type=int, default=5)
    q = s.add_parser("capture")
    q.add_argument("source", type=Path)
    q.add_argument("out", type=Path)
    q.add_argument("--snapshot-id", required=True)
    q.add_argument("--at", type=int, required=True)
    q = s.add_parser("verify")
    q.add_argument("root", type=Path)
    q.add_argument("--pin", required=True)
    q = s.add_parser("replicate")
    q.add_argument("source", type=Path)
    q.add_argument("out", type=Path)
    q.add_argument("--pin", required=True)
    q = s.add_parser("restore")
    q.add_argument("replica", type=Path)
    q.add_argument("out", type=Path)
    q.add_argument("--pin", required=True)
    for name in ("incident", "started", "finished", "max-rpo", "max-rto"):
        q.add_argument("--" + name, type=int, required=True)
    q = s.add_parser("retention")
    q.add_argument("catalog", type=Path)
    for name in ("as-of", "keep-verified", "max-age"):
        q.add_argument("--" + name, type=int, required=True)
    args = p.parse_args(argv)
    try:
        if args.command == "seed":
            out = seed(args.out, args.through, args.count)
        elif args.command == "capture":
            out = capture(args.source, args.out, args.snapshot_id, args.at)
        elif args.command == "verify":
            out = verify(args.root, args.pin)
        elif args.command == "replicate":
            out = replicate(args.source, args.out, args.pin)
        elif args.command == "restore":
            out = restore(args.replica, args.out, args.pin, incident=args.incident,
                          started=args.started, finished=args.finished, max_rpo=args.max_rpo, max_rto=args.max_rto)
        else:
            out = retention_plan(read_json(args.catalog), args.as_of, args.keep_verified, args.max_age)
    except (EvidenceError, LabError) as err:
        print(json.dumps({"result": "REFUSED", "reason": str(err)}, sort_keys=True))
        return 2
    except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
        print(json.dumps({"result": "REFUSED", "reason": "invalid or unavailable local evidence"}))
        return 2
    print(json.dumps(out, sort_keys=True, indent=2))
    return 1 if out["result"] == "HOLD" else 0


if __name__ == "__main__":
    sys.exit(cli())
