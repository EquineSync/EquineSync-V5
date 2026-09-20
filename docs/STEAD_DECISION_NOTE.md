# Stead: decision note and accession-or-supersession record (FD-2026-09-09-04)

Status: `RECORDED, SUPERSESSION IN EFFECT` for V0.3.1 — founder decision, 9 Sep 2026: Stead is authorized as V5 scope. The V0.3.1 component must be accessioned by exact bytes if used; otherwise it is explicitly superseded by the V5 implementation record before any launch claim references Stead. **20 Sep 2026 (FD-2026-09-20-29):** the V0.3.1 artwork was never supplied; on the founder's direction a fresh superseding version, V5 Stead 1.0.0, was built and accessioned by exact bytes (section 4). Its scope is exactly the six answers recorded in `docs/STEAD_OPTIONS_NOTE_2026-09-20.md`; the evidence is `docs/stead/STEAD_V5_ACCESSION_EVIDENCE_2026-09-20.md`.

## 1. What the repository holds

A search of the whole V5 repository (source, docs, frontend, scripts, operating-reference material) on 9 Sep 2026 found **no component, module, package, document, or asset named Stead**, and no file identifying itself as Stead V0.3.1. The only occurrences of the string are this note and the founder-decision register. The V0.3.1 artifact, if it exists, is held outside this repository by the founder.

## 2. The rule this note puts into effect

Until a Stead V0.3.1 artifact is accessioned by exact bytes (section 3), **Stead is explicitly superseded by the V5 implementation record**: any capability that Stead was to provide is, for launch purposes, whatever the V5 code and its proof documents say it is, and no launch claim may reference Stead by name. This is the "otherwise" branch of FD-2026-09-09-04, and it is in effect now.

When an artifact is accessioned, the record in section 3 is what makes "Stead V0.3.1" a claimable component; the record must exist before the name appears in any launch claim, readiness page, or customer-facing copy.

## 3. Accession by exact bytes

Accession means recording, for every file in the artifact, its byte length and SHA-256 digest, plus a digest over the whole manifest, so that "the V0.3.1 component" is a fixed set of bytes and nothing else. The record is produced by `backend/scripts/stead_accession.py`:

```bash
python backend/scripts/stead_accession.py --artifact /path/to/stead-v0.3.1 --version 0.3.1 \
  --output docs/stead/STEAD_V0.3.1_ACCESSION.json
```

The script walks the artifact (a directory or a single file), hashes every file, and writes a JSON record with:

| Field | Meaning |
| --- | --- |
| `component`, `version` | `Stead`, the version being accessioned (`0.3.1`) |
| `accessioned_at` | UTC timestamp |
| `artifact_root` | the path that was hashed (recorded as given; not required to exist later) |
| `files[]` | `path` (relative), `bytes`, `sha256` for every file, sorted by path |
| `file_count`, `total_bytes` | totals |
| `manifest_sha256` | SHA-256 over the sorted `path:sha256:bytes` lines, the single digest that identifies the accession |
| `decision` | `FD-2026-09-09-04` |
| `supersession` | `"lifted"` once this record is committed; until then `"in_effect"` |

The record, and the artifact bytes themselves, are committed under `docs/stead/` (or the artifact is stored on Cloudflare R2 with its manifest digest recorded here) by a founder-approved PR. Any later change to the artifact is a new accession with a new version.

## 4. Accession record

| Version | Accession record | Manifest SHA-256 | Status |
| --- | --- | --- | --- |
| 0.3.1 | none yet | none | **superseded by the V5 implementation record** (section 2); artwork never supplied, superseded by 1.0.0 (V5) on 20 Sep 2026 |
| 1.0.0 (V5) | `docs/stead/STEAD_V5_1.0.0_ACCESSION.json` | `8d65f891b3b0a3f199873381abfc2cffa443df5ead57c99261685ff77fc6bf49` | accessioned 20 Sep 2026 over `frontend/src/components/stead/` (Stead.jsx, SteadBadgeArt.jsx, stead.css); founder approval is the merge of the accession PR (FD-2026-09-20-29, answer 6) |

## What this note does not do

- It does not import, vendor, or reference Stead code: none is in the repository.
- It does not describe what Stead does; the founder holds that context. The note records only the decision and the mechanics of accession.
- It does not permit a launch claim naming Stead while the accession row above reads "none yet".
