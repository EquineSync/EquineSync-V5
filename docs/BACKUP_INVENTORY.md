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
| MongoDB `DB_NAME` on `MONGO_URL` | Collections the code names: `db.<name>`, `db["<name>"]`, `*_COLLECTION` constants, constants used as `db[NAME]`, a name passed to a helper method right after the database handle (`ledger.claim(db, "<name>", ...)`), `collection=` / `collections=` keyword arguments, and the entries of module-level `*COLLECTIONS` and `NAME_ONLY` tuples, lists and sets (not dicts) | Yes, every collection that exists |
| File object store | `STORAGE_*` configuration names | No |
| AI source object store | `AI_STORAGE_*` configuration names | No |
| Environment and vault | Names read through `os.environ`, `os.getenv`, environment-mapping helpers and same-named constants, split into secret references and plain configuration by name. A name read another way can be missed | No |
| Provider-held records | Stripe, Resend, Twilio, Firebase | No |
| Database users and roles | (Atlas project) | No |
| Private-recovery keyrings | R39 custody | No |

Many reads take the collection name from a variable (`db[collection]`), so
a static scan cannot list every collection. Restore rehearsal Run 1 (7 Nov
2026) found seven collections the scan then missed, all named as strings;
the string forms above were added for them. Still missed: dict-valued or
class-level name constants, names built by concatenation, and a database
handle under another name (`store`). Run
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
| Frequency | Database: Atlas takes a snapshot every 6 hours and keeps continuous point-in-time backup (observed 13 Dec 2026, `docs/SERVICE_PROVIDER_REGISTER.md`). The hand captures of 18 Sep and 19 Oct predate that. Object stores: no schedule (Promotion 75 item P3) | Database: set by the Atlas policy. Object stores: missing | FF-44-P01 accountable lead |
| Retention | Database: target 30 days unless provider defaults require longer (product answer 3e5-3, #1524; `docs/SERVICE_PROVIDER_REGISTER.md`). The policy observed on 13 Dec 2026 still keeps the longer tiers below, which expire on their original schedules. Object stores: the 7-day recovery window decided under B28 | Database: target set; the observed policy is longer. Object stores: decided, not applied | FF-44-P01 accountable lead |
| Encryption | October 19 receipts record a ciphertext hash. Independent key custody is recorded only for the Item2 private-recovery row. September gzip dump: not encrypted | Per capture, not policy | Custodian; R39 for key custody |
| Access | Production keeps no standing read user. The custodian creates a temporary one for each dump and deletes it by hand afterwards; `rehearsal_restore.sh backup` reminds, it does not delete | Practice, not policy | Custodian |
| Isolation | Restore targets the Financial Assurance cluster or a local process, never `ESProduction` (script guards) | Bound in tooling | Custodian |
| RPO / RTO | **RPO 15 minutes, RTO 4 hours.** Product answer of 27 Oct 2026: "Adopt the PIA's RPO 15 min / RTO 4 h." Source: BPF PIA V0.2 BPF-METRIC-012. Elapsed tool time is still not a measurement of either (runbook §2) | Adopted. Not yet measured: since the M10 tier, point-in-time restore can in principle reach a 15-minute point, but no restore has measured either value | Product owner (adopted) |
| Atlas snapshots | `ESProduction` is M10 with Cloud Backup and point-in-time restore, observed 13 Dec 2026 (`docs/SERVICE_PROVIDER_REGISTER.md`): a 7-day restore window, and snapshots every 6 hours kept 7 days, daily kept 7 days, weekly kept 4 weeks, monthly kept 12 months and yearly kept 1 year. The cluster moved from M0 to M10 on 28 Oct 2026 (`docs/OPERATIONAL_INCIDENT_OWNERSHIP.md`), the change the Promotion 75 checklist listed as item P1 | In place. This document records no restore from these snapshots | Custodian |
| Object store backup | No capture of `STORAGE_*` or `AI_STORAGE_*` buckets yet. Founder decision B28 (27 Oct): a copy every 15 minutes or less, with a 7-day recovery window for deleted files. R2 has no replication, versioning or soft delete, so `backend/scripts/object_store_copy.py` does it. The copy bucket only gains objects: `sync` stores each new or changed file as a new version and never deletes; `reconcile` keeps each version until 7 days after it was replaced, and a file's latest version until 7 days after the file left the main bucket. Both run every 15 minutes or less, alert on implausibly many changed or missing files in a day, refuse to delete during a sudden mass deletion or with a wrong clock, and never delete anything the 7-day lock still covers, so the lock can cover the whole copy bucket. A file can be restored as it was at any time in the window. Built, not scheduled | Decided; tool built; applying it (copy bucket, 7-day lock, schedule) is Promotion 75 item P3 | Founder (P3 approval); custodian runs it |

Readiness is not claimed while any row is Missing, Not bound, not yet met,
not yet measured or not yet applied. A created backup alone does not prove recovery. FF-44-R004 restore
evidence is separate: after the M10 change, a restore rehearsal into an
isolated target proves it (founder decision, 27 Oct 2026).
