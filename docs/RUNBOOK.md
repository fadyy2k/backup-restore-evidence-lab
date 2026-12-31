# Operator runbook: synthetic recovery assurance

## Plan and evidence
Use a new working directory, fixed source inventory, distinct nonnested capture/replica/restore directories, independent manifest pin, and explicit synthetic recovery objectives. Review the manual CLI in the README.

1. Seed the closed fixture; verify intended artifacts.
2. Capture with the backup API; retain the manifest pin independently of the destination.
3. Replicate; verify destination only using the retained pin.
4. Restore in a new directory from replica input alone.
5. Inspect exact manifest pin, byte evidence, logical digest, row count and objective statuses.
6. Retain reports and unresolved exceptions. A reviewable report does not authorize production changes.

| Outcome | Next step |
|---|---|
| Exit 0 | Review synthetic scope and evidence. |
| Exit 1 / HOLD | Restore verified, objective breached; assess fresher recovery point or workflow delay. |
| Exit 2 / REFUSED | Preserve evidence and investigate before any retry. |
| Pin mismatch | Investigate substitution; never re-pin merely to pass. |
| Missing or extra artifact | Reconcile against intended inventory. |
| Hash mismatch | Check separately retained copy. |
| Logical mismatch | Investigate database/index consistency. |
| Existing destination | Choose a fresh location; never overwrite. |

Retention is a preview of catalog claims only. Independently verify a real hold, minimum evidence and approval before a separately authorized change; this lab never deletes anything.

## Operational handoff
For actual systems, document scope/version, source and copy identity, independent readback, restore transcript, application and dependency acceptance, measured RPO/RTO, exceptions, owner and rollback. Protect credentials, customer information and infrastructure details; none belong in this synthetic portfolio.
