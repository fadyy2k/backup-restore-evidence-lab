import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from backup_lab import (ARTIFACTS, EvidenceError, LabError, capture, canonical, digest, replicate,
                        restore, retention_plan, seed, verify)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="backup-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.src = self.root / "source"
        self.snap = self.root / "snapshot"
        self.copy = self.root / "copy"
        seed(self.src, 100, 6)
        self.receipt = capture(self.src, self.snap, "lab-snapshot-a", 102)
        self.pin = self.receipt["manifest_pin"]
        replicate(self.snap, self.copy, self.pin)

    def recovery(self, **kw):
        opts = dict(incident=106, started=108, finished=111, max_rpo=10, max_rto=8)
        opts.update(kw)
        return restore(self.copy, self.root / "restored", self.pin, **opts)

    def rewrite_manifest(self, edit):
        p = self.copy / "manifest.json"
        obj = json.loads(p.read_text())
        edit(obj)
        raw = canonical(obj)
        p.write_bytes(raw)
        return digest(raw)

    def test_actual_database_logical_recovery(self):
        proof = self.recovery()
        self.assertEqual(proof["result"], "RECOVERY_VERIFIED")
        self.assertEqual(proof["logical"], self.receipt["logical"])
        self.assertTrue(proof["restore_verified"])
        self.assertFalse(proof["production_authorized"])
        with sqlite3.connect(self.root / "restored" / "readings.sqlite3") as db:
            self.assertEqual(db.execute("SELECT count(*),max(tick) FROM readings").fetchone(), (6, 100))

    def test_restore_needs_only_independent_copy(self):
        self.src.rename(self.root / "unavailable-source")
        self.snap.rename(self.root / "unavailable-backup")
        self.assertEqual(self.recovery()["result"], "RECOVERY_VERIFIED")

    def test_capture_has_fixed_inventory_and_pin(self):
        self.assertEqual(set(x.name for x in self.snap.iterdir()), set(ARTIFACTS) | {"manifest.json"})
        self.assertEqual(digest((self.snap / "manifest.json").read_bytes()), self.pin)
        self.assertEqual(verify(self.copy, self.pin)["logical"], self.receipt["logical"])

    def test_corrupt_copy_detected_before_restore_directory(self):
        with (self.copy / "index.json").open("ab") as f:
            f.write(b"x")
        with self.assertRaisesRegex(EvidenceError, "digest"):
            self.recovery()
        self.assertFalse((self.root / "restored").exists())

    def test_corrupt_sqlite_detected(self):
        with (self.copy / "readings.sqlite3").open("r+b") as f:
            f.write(b"bad header")
        with self.assertRaises(EvidenceError):
            verify(self.copy, self.pin)

    def test_missing_artifact(self):
        (self.copy / "readings.sqlite3").unlink()
        with self.assertRaisesRegex(EvidenceError, "missing"):
            verify(self.copy, self.pin)

    def test_extra_artifact_refused(self):
        (self.copy / "extra.bin").write_bytes(b"x")
        with self.assertRaisesRegex(EvidenceError, "unexpected"):
            verify(self.copy, self.pin)

    def test_malformed_external_pin(self):
        with self.assertRaises(LabError):
            verify(self.copy, "x")

    def test_rewritten_manifest_fails_retained_pin(self):
        self.rewrite_manifest(lambda x: x.update(snapshot_id="lab-other"))
        with self.assertRaisesRegex(EvidenceError, "pin mismatch"):
            verify(self.copy, self.pin)

    def test_rewritten_logical_receipt_fails_recheck_on_new_pin(self):
        pin = self.rewrite_manifest(lambda x: x["logical"].update(row_count=7))
        with self.assertRaisesRegex(EvidenceError, "logical"):
            verify(self.copy, pin)

    def test_index_change_refused_even_with_recomputed_pin(self):
        p = self.copy / "index.json"
        obj = json.loads(p.read_text())
        obj["rows"][0][3] += 1
        raw = canonical(obj)
        p.write_bytes(raw)
        def edit(x):
            item = next(y for y in x["artifacts"] if y["name"] == "index.json")
            item.update(size=len(raw), sha256=digest(raw))
        pin = self.rewrite_manifest(edit)
        with self.assertRaisesRegex(EvidenceError, "reconciliation"):
            verify(self.copy, pin)

    def test_invalid_sqlite_refused_even_with_recomputed_pin(self):
        p = self.copy / "readings.sqlite3"
        raw = b"invalid SQLite data"
        p.write_bytes(raw)
        def edit(x):
            item = next(y for y in x["artifacts"] if y["name"] == "readings.sqlite3")
            item.update(size=len(raw), sha256=digest(raw))
        pin = self.rewrite_manifest(edit)
        with self.assertRaises(EvidenceError):
            verify(self.copy, pin)

    def test_path_traversal_name_refused_even_if_pin_matches(self):
        pin = self.rewrite_manifest(lambda x: x["artifacts"][0].update(name="../fixture.json"))
        with self.assertRaisesRegex(LabError, "unsafe artifact"):
            verify(self.copy, pin)

    def test_duplicate_name_refused(self):
        pin = self.rewrite_manifest(lambda x: x["artifacts"][0].update(name=x["artifacts"][1]["name"]))
        with self.assertRaisesRegex(LabError, "duplicate"):
            verify(self.copy, pin)

    def test_duplicate_json_key_refused(self):
        p = self.copy / "manifest.json"
        raw = p.read_bytes().replace(b'"schema":1', b'"schema":1,"schema":1')
        p.write_bytes(raw)
        with self.assertRaises(LabError):
            verify(self.copy, digest(raw))

    def test_noncanonical_manifest_refused(self):
        p = self.copy / "manifest.json"
        raw = json.dumps(json.loads(p.read_bytes()), indent=3).encode()
        p.write_bytes(raw)
        with self.assertRaisesRegex(EvidenceError, "canonical"):
            verify(self.copy, digest(raw))

    def test_symlink_artifact_refused(self):
        (self.copy / "fixture.json").unlink()
        (self.copy / "fixture.json").symlink_to(self.src / "fixture.json")
        with self.assertRaises(EvidenceError):
            verify(self.copy, self.pin)

    def test_hardlinked_artifact_refused(self):
        (self.copy / "fixture.json").unlink()
        os.link(self.src / "fixture.json", self.copy / "fixture.json")
        with self.assertRaises(EvidenceError):
            verify(self.copy, self.pin)

    def test_symlink_parent_refused(self):
        alias = self.root / "alias"
        alias.symlink_to(self.copy, target_is_directory=True)
        with self.assertRaisesRegex(LabError, "symbolic"):
            verify(alias, self.pin)

    def test_nested_destination_refused(self):
        with self.assertRaisesRegex(LabError, "separate"):
            replicate(self.copy, self.copy / "nested", self.pin)

    def test_existing_destination_never_overwritten(self):
        out = self.root / "restored"
        out.mkdir()
        sentinel = out / "sentinel"
        sentinel.write_bytes(b"keep me")
        with self.assertRaisesRegex(LabError, "exist"):
            self.recovery()
        self.assertEqual(sentinel.read_bytes(), b"keep me")

    def test_source_not_fixture_refused(self):
        (self.src / "fixture.json").write_bytes(b'{"schema":1,"kind":"nonsynthetic"}')
        with self.assertRaisesRegex(EvidenceError, "synthetic"):
            capture(self.src, self.root / "bad", "lab-bad", 103)

    def test_missing_source_consistency_refused(self):
        with sqlite3.connect(self.src / "readings.sqlite3") as db:
            db.execute("UPDATE readings SET milli_c=0 WHERE id=1")
        with self.assertRaisesRegex(EvidenceError, "reconciliation"):
            capture(self.src, self.root / "bad", "lab-bad", 103)

    def test_snapshot_tick_must_follow_last_data(self):
        with self.assertRaisesRegex(LabError, "predate"):
            capture(self.src, self.root / "bad", "lab-bad", 99)

    def test_rpo_includes_capture_staleness(self):
        proof = self.recovery()
        self.assertEqual(proof["synthetic_timing"]["rpo"], 6)  # incident minus data, not capture
        self.assertEqual(proof["synthetic_timing"]["rto"], 5)  # incident until recovered incl. waiting

    def test_rpo_breach_reports_verified_but_not_ready(self):
        proof = self.recovery(max_rpo=5)
        self.assertEqual(proof["result"], "HOLD")
        self.assertTrue(proof["restore_verified"])
        self.assertFalse(proof["ready_for_independent_review"])
        self.assertEqual(proof["synthetic_timing"]["breaches"], ["RPO"])

    def test_rto_breach(self):
        proof = self.recovery(max_rto=4)
        self.assertEqual(proof["synthetic_timing"]["breaches"], ["RTO"])

    def test_exact_objective_boundary_passes(self):
        proof = self.recovery(max_rpo=6, max_rto=5)
        self.assertTrue(proof["ready_for_independent_review"])

    def test_nonmonotonic_recovery_clock_refused(self):
        with self.assertRaises(LabError):
            self.recovery(finished=107)

    def test_incident_before_capture_refused(self):
        with self.assertRaises(LabError):
            self.recovery(incident=101)

    def test_boolean_timestamp_refused(self):
        with self.assertRaises(LabError):
            self.recovery(max_rpo=True)

    def test_replicate_refuses_corrupt_source_without_destination(self):
        (self.snap / "fixture.json").write_bytes(b"unexpected")
        out = self.root / "failed-copy"
        with self.assertRaises(EvidenceError):
            replicate(self.snap, out, self.pin)
        self.assertFalse(out.exists())

    def test_parent_traversal_refused(self):
        with self.assertRaisesRegex(LabError, "traversal"):
            verify(self.copy / ".." / "copy", self.pin)


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.items = json.loads((Path(__file__).resolve().parent.parent / "fixtures" / "catalog.json").read_bytes())

    def plan(self, **kw):
        opts = dict(as_of=150, keep_verified=2, max_age=20)
        opts.update(kw)
        return retention_plan(self.items, **opts)

    def test_keep_minimum_verified_and_holds(self):
        plan = self.plan()
        decisions = {x["snapshot_id"]: x["decision"] for x in plan["decisions"]}
        self.assertEqual(decisions, {"lab-recent": "KEEP_MINIMUM_VERIFIED", "lab-last": "KEEP_MINIMUM_VERIFIED",
                                     "lab-held": "KEEP_EXPLICIT_HOLD", "lab-old": "REVIEW_CANDIDATE_ONLY",
                                     "lab-unverified": "KEEP_EVIDENCE_INCOMPLETE"})
        self.assertFalse(plan["deletion_authorized"])
        self.assertFalse(plan["claims_independently_verified"])

    def test_no_review_candidate_when_minimum_not_met(self):
        plan = self.plan(keep_verified=10)
        self.assertNotIn("REVIEW_CANDIDATE_ONLY", [x["decision"] for x in plan["decisions"]])

    def test_protect_age_threshold_boundary(self):
        plan = self.plan(max_age=70)
        decision = next(x["decision"] for x in plan["decisions"] if x["snapshot_id"] == "lab-old")
        self.assertEqual(decision, "KEEP_RECENT")

    def test_reject_duplicate_pin(self):
        self.items[1]["manifest_pin"] = self.items[0]["manifest_pin"]
        with self.assertRaisesRegex(LabError, "duplicate"):
            self.plan()

    def test_reject_duplicate_id(self):
        self.items[1]["snapshot_id"] = self.items[0]["snapshot_id"]
        with self.assertRaisesRegex(LabError, "duplicate"):
            self.plan()

    def test_reject_restore_claim_without_replica(self):
        self.items[-1]["restore_verified"] = True
        with self.assertRaisesRegex(LabError, "inconsistent"):
            self.plan()

    def test_deterministic_order_even_reversed_catalog(self):
        initial = self.plan()
        self.items.reverse()
        self.assertEqual(initial, self.plan())


class CLITests(unittest.TestCase):
    def test_full_demo_expected_outcomes(self):
        root = Path(__file__).resolve().parent.parent
        proc = subprocess.run([sys.executable, "-B", str(root / "demo.py")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result, json.loads((root / "fixtures" / "expected-demo.json").read_text()))
        self.assertFalse(result["production_authorized"])
        self.assertFalse(result["deletion_authorized"])


if __name__ == "__main__":
    unittest.main()
