# Backup & Restore Evidence Lab

![Backup and recovery assurance reference architecture](docs/showcase.svg)

**Start here:** [Engineering case study](CASE-STUDY.md) · [Operator runbook](docs/RUNBOOK.md) · [ADR](docs/ADR-001.md) · [CI workflow](.github/workflows/checks.yml)

A backup artifact is not a recovery result. This independently authored lab captures a closed synthetic SQLite database and related file evidence, pins an exact manifest, verifies a separate copy through readback, restores from that copy alone, and reconciles database and file state. The implementation and results are newly constructed and offline: not a production agent, cloud transfer, historical company record or storage guarantee.

## Architecture

```mermaid
flowchart LR
    A[Closed source database + index] --> B[SQLite capture]
    B --> C[Canonical manifest pin]
    C --> D[Separate local replica]
    D --> E[Destination-only readback]
    E --> F[Fresh isolated restore]
    F --> G[Logical reconciliation]
    G --> H[RPO / RTO review]
    J[Catalog claims] --> K[Retention preview only]
    E -->|Untrusted| I[Refuse]
    H -->|Objective breach| L[Hold]
```

| Control | Actual implementation |
|---|---|
| Capture | Actual SQLite backup API; fixed artifact inventory; reconcile database and JSON before and after. |
| Replica | Fresh local directory, exact byte lengths and SHA-256, independently retained canonical manifest pin, re-read destination. |
| Recovery | New destination using replica alone; SQLite integrity/schema, exact rows, index reconciliation and logical digest. |
| Objectives | Distinguish verified restore from objective breach; no production authorization. |
| Retention | Review-only catalog classification protects minimum asserted verified snapshots, explicit hold and incomplete evidence. |

## Reproduce

Python 3.10+ standard library only.

```bash
python -B demo.py
python -B -m unittest discover -s tests -v
```

41 local tests. Actual CLI demo subprocesses create six fictitious rows, capture at tick 102 with data through tick 100, incident tick 106, start 108, finish 111. RPO=6 (incident minus data-through), RTO=5 (completion minus incident). Synthetic logical ticks, **not measured production performance**. Corruption and missing artifacts are REFUSED, objective breach is HOLD even though recovery verified, retention emits one review candidate only and explicitly no deletion authority. See [expected output](fixtures/expected-demo.json). CI runs tests and compares actual CLI demo on 3.10/3.12; hosted CI is not asserted until checked.

## Manual CLI

```bash
mkdir lab-work
python -B backup_lab.py seed lab-work/source --through 100 --count 6
python -B backup_lab.py capture lab-work/source lab-work/backup --snapshot-id lab-snapshot-a --at 102 > lab-work/capture.json
PIN=$(python -c 'import json; print(json.load(open("lab-work/capture.json"))["manifest_pin"])')
python -B backup_lab.py replicate lab-work/backup lab-work/replica --pin "$PIN"
python -B backup_lab.py verify lab-work/replica --pin "$PIN"
python -B backup_lab.py restore lab-work/replica lab-work/restored --pin "$PIN" --incident 106 --started 108 --finished 111 --max-rpo 10 --max-rto 8
python -B backup_lab.py retention fixtures/catalog.json --as-of 150 --keep-verified 2 --max-age 20
```

Exit 0: successful command; exit 1: restored but objective breach HOLD; exit 2: invalid or untrusted evidence REFUSED. New destination only; no symlink, hardlink, traversal, nested paths or overwrite. Fixed synthetic fixture is closed and quiescent (no live/WAL); checks assume exclusive local directories, not a race-proof sandbox. Local directories are not actual offsite; retained hash pin is not a signature or authorization. Real deployment needs independently controlled immutable/encrypted storage, key recovery, live database and transaction-log consistency, isolated business acceptance and measured objectives. Catalog assertions are not authenticated; deletion is always false. See the runbook.
