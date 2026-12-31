"""Run an isolated end-to-end exercise through the real CLI, with fault cases."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


CLI = Path(__file__).with_name("backup_lab.py")


def run(*args, expected=0):
    proc = subprocess.run([sys.executable, "-B", str(CLI), *map(str, args)],
                          capture_output=True, text=True)
    if proc.returncode != expected:
        raise RuntimeError(f"expected exit {expected}, got {proc.returncode}: {proc.stdout} {proc.stderr}")
    return json.loads(proc.stdout)


def demo():
    with tempfile.TemporaryDirectory(prefix="backup-fixture-") as tmp:
        root = Path(tmp)
        source, backup, replica, recovered = [root / n for n in ("source", "backup", "replica", "restored")]
        run("seed", source, "--through", 100, "--count", 6)
        receipt = run("capture", source, backup, "--snapshot-id", "lab-snapshot-demo", "--at", 102)
        pin = receipt["manifest_pin"]  # External retention modeled in the driver, not in replica.
        copy = run("replicate", backup, replica, "--pin", pin)
        # The restore input is only the independent local replica (no source DB reference).
        args = ["--pin", pin, "--incident", "106", "--started", "108", "--finished", "111",
                "--max-rpo", "10", "--max-rto", "8"]
        restored = run("restore", replica, recovered, *args)
        hold = run("restore", replica, root / "slow-restore", "--pin", pin,
                   "--incident", "106", "--started", "108", "--finished", "111",
                   "--max-rpo", "5", "--max-rto", "4", expected=1)
        damage = root / "damage"
        missing = root / "missing"
        shutil.copytree(replica, damage)
        shutil.copytree(replica, missing)
        # Only explicitly disposable copies are altered for test fault injection.
        with (damage / "index.json").open("ab") as f:
            f.write(b"damaged")
        (missing / "readings.sqlite3").unlink()
        corrupted = run("verify", damage, "--pin", pin, expected=2)
        absent = run("verify", missing, "--pin", pin, expected=2)
        retention = run("retention", Path(__file__).with_name("fixtures") / "catalog.json",
                        "--as-of", 150, "--keep-verified", 2, "--max-age", 20)
        return {
            "synthetic_exercise": True,
            "capture": receipt["result"],
            "independent_copy": copy["result"],
            "recovery": restored["result"],
            "verified_rows": restored["logical"]["row_count"],
            "rpo_ticks": restored["synthetic_timing"]["rpo"],
            "rto_ticks": restored["synthetic_timing"]["rto"],
            "objective_breach_decision": hold["result"],
            "breaches": hold["synthetic_timing"]["breaches"],
            "corruption": corrupted["result"],
            "missing_artifact": absent["result"],
            "retention_review_count": sum(x["decision"] == "REVIEW_CANDIDATE_ONLY"
                                          for x in retention["decisions"]),
            "production_authorized": restored["production_authorized"],
            "deletion_authorized": retention["deletion_authorized"],
        }


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2, sort_keys=True))
