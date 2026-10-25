# Backup inventory and policy evidence (FF-44-R003)

Status: source-derived inventory plus the operating values a backup policy
needs. This records what exists and what is missing. It runs no backup.
Procedure and history live in `docs/STAGING_REHEARSAL_RUNBOOK.md`; this
document does not repeat them.

## 1. Inventory, read from the code

`python backend/scripts/backup_inventory.py` prints the inventory as JSON.
It reads the tracked files at HEAD and cites the source commit, whether the
working tree had uncommitted Python changes, and a SHA256 of its own content.
A backup or restore record can therefore name exactly what it was compared
against. It never reads
an environment value, a database or an object.

| Store | What the inventory lists | In a `mongodump` of the app database? |
| --- | --- | --- |
| MongoDB `DB_NAME` on `MONGO_URL` | Collections the code names: `db.<name>`, `db["<name>"]`, `*_COLLECTION` constants, constants used as `db[NAME]` | Yes, every collection that exists |
| File object store | `STORAGE_*` configuration names | No |
| AI source object store | `AI_STORAGE_*` configuration names | No |
| Environment and vault | Names read through `os.environ`, `os.getenv`, environment-mapping helpers and same-named constants, split into secret references and plain configuration by name. A name read another way can be missed | No |
| Provider-held records | Stripe, Resend, Twilio, Firebase | No |
| Database users and roles | (Atlas project) | No |
| Private-recovery keyrings | R39 custody | No |

Many reads take the collection name from a variable (`db[collection]`), so
a static scan cannot list every collection. Run
`backup_inventory.py --compare-dump <dump dir>/<db>` against a real dump. It
reads file names only. It lists collections the dump holds that the code does
not name, and code-named collections the dump lacks. A collection that was
never created also shows as missing, so the output is for review, not a
verdict.

## 2. Policy values

Each value is required before backup readiness can be claimed. A blank stays
blank. It is not filled with an assumed default.

| Value | Current evidence | Status | Responsible |
| --- | --- | --- | --- |
| Included stores | Section 1; September 18 cutover dump: 93 collections; October 19 restores: 131 collections | Database only. Object stores, keyrings and provider records not covered | Operational backup/restore custodian (Rian Ray, runbook §1) |
| Capture consistency boundary | A live `mongodump` start/end window is not an atomic point (runbook §2) | Not bound | Custodian with implementation lead |
| Frequency | No schedule. Captures were taken by hand on 18 Sep and 19 Oct | Missing | FF-44-P01 accountable lead |
| Retention | None adopted | Missing | FF-44-P01 accountable lead |
| Encryption | October 19 receipts record a ciphertext hash. Independent key custody is recorded only for the Item2 private-recovery row. September gzip dump: not encrypted | Per capture, not policy | Custodian; R39 for key custody |
| Access | Production keeps no standing read user. The custodian creates a temporary one for each dump and deletes it by hand afterwards; `rehearsal_restore.sh backup` reminds, it does not delete | Practice, not policy | Custodian |
| Isolation | Restore targets the Financial Assurance cluster or a local process, never `ESProduction` (script guards) | Bound in tooling | Custodian |
| RPO / RTO | None adopted. Elapsed tool time is not an objective (runbook §2) | Missing | FF-44-P01 accountable lead |
| Atlas snapshots | `ESProduction` is M0: no Cloud Backup snapshots | Not available on this tier | Founder (tier decision) |
| Object store backup | No capture of `STORAGE_*` or `AI_STORAGE_*` buckets recorded | Missing | Custodian |

Readiness is not claimed while any row is Missing or Not bound. A created
backup alone does not prove recovery. FF-44-R004 restore evidence is
separate.
