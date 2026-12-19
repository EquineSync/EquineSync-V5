# Stead: decision note and accession-or-supersession record (FD-2026-09-09-04)

Status: `LIVE ON PRODUCTION` (22 Sep 2026; accessioned 20 Sep) — founder decision, 9 Sep 2026 (FD-2026-09-09-04): Stead is authorized as V5 scope; the V0.3.1 component must be accessioned by exact bytes if used, otherwise it is explicitly superseded by the V5 implementation record before any launch claim references Stead. The supersession was in effect from 9 to 20 Sep 2026 while no artifact existed in the repository. **20 Sep 2026 (evening):** the founder supplied the V0.3.1 material (the founder-approved Core Navigation Visual-System PIA section V0.3.1 and the found Stead asset set) and it is accessioned by exact bytes in section 4; V5 Stead 1.0.0 (FD-2026-09-20-29) is the implementation of that artifact's default pose, accessioned beside it. No launch claim may reference Stead by name beyond what these two records cover. **22 Sep 2026:** promotion 3 (#170, 4a5dd2a) and the history repair (#175, 95738fd) carried V5 Stead 1.0.0 to production; Cowork set `REACT_APP_ENABLE_STEAD=true` on the Vercel Production environment (Directive 22) and www serves `main.2948fb64.js` with the flag inlined and no badge on a denied route under a signed-in session. The staging Gate D set (`docs/stead/GATE_D_SCREENSHOTS_2026-09-21.md`) is the visual proof; the production proof is the bundle and DOM checks in the Directive 22 hand-back.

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
| 0.3.1 | `docs/stead/STEAD_V0.3.1_ACCESSION.json` (bytes under `docs/stead/v0.3.1/`) | `f215f83ee8b8dedbd46a6bdaedacc4253b22fe66177980afb3a476d66e46890f` | accessioned 20 Sep 2026: 8 files, 4564748 bytes (Equine Sync Stead Canter Left.jpeg, Equine Sync Stead Canter Right.jpeg, Equine Sync Stead Jump.jpeg, Equine Sync Stead Wave.jpeg, Equine Sync Stead.jpeg, EquineSync Brand Identity Board.png, EquineSync Brand Identity Style Guide.png, EquineSync_Core_Navigation_Visual_System_PIA_Section_V0_3_1_Founder_Approved.md). Supersession lifted. |
| 1.0.0 (V5) | `docs/stead/STEAD_V5_1.0.0_ACCESSION.json` | `c1b3799906c49c0cec8818abfc5962ce480f916cf51a97b6330fe32ffaca4eb0` | accessioned 20 Sep 2026 over `frontend/src/components/stead/` (Stead.jsx, stead-default.png, stead.css); the badge is the V0.3.1 default pose with the campaign yellow removed; founder approval is the merge of the accession PR (FD-2026-09-20-29, answer 6) |
| 1.1.0 (V5) | `docs/stead/STEAD_V5_1.1.0_ACCESSION.json` | `364758ea106c684db37fa388b32a0d9e2e72aca933a329247f7878b34a910081` | accessioned 8 Nov 2026 over `frontend/src/components/stead/` (Stead.jsx, SteadLaunchWave.jsx, stead-default.png, stead-launch-wave.css, stead-wave-lift.png, stead-wave-reach.png, stead-wave-rest.png, stead.css); adds the launch wave, three V0.3.1 wave poses with the campaign yellow removed by `backend/scripts/stead_wave_frames.py`, behind `REACT_APP_ENABLE_STEAD_LAUNCH_WAVE`; founder answer 8 Nov 2026 "Yes, once a day" (`docs/stead/STEAD_LAUNCH_WAVE_2026-11-08.md`); the 1.0.0 files are unchanged |

## 5. The AI assistant (FD-2026-12-18-01, 18 Dec 2026)

FD-2026-12-18-01 (`docs/FOUNDER_DECISIONS_2026-12-18.md`) makes Stead the face of the in-app AI assistant: on the chat button and at the top of the chat. For the assistant it retires FD-2026-09-20-29's "decorative only" and "Nothing beyond this scope is authorized". The badge's other rules stand: one reveal per session, the reveal suppressed under reduced motion (the still badge shows), no durable cross-session state, never on a denied route or in a denied state (`frontend/src/lib/steadPolicy.js`), and a per-environment switch.

- The Stead image itself stays hidden from assistive technology, unfocusable, and with no name or handler of its own (`frontend/src/components/Stead.test.jsx`); the button around it carries the label and the action. Where `steadPolicy.js` refuses the badge, the image is left out and the button shows its label alone. Today `steadAllowed` admits only the two existing surfaces, so the step that builds the button adds its surface to `steadPolicy.js`, with tests.

- The assistant uses the accessioned artwork. A new pose, crop or size for the chat button is a new accession version under section 3, recorded in section 4 before it ships.
- The assistant's files are the only new places that may name Stead. `test_repository_holds_no_stead_component` (`backend/tests/test_service_register_and_stead.py`) names them, and still fails for any other file.
- No assistant code exists yet. Each step is its own pull request behind its own switch, off by default.

## What this note does not do

- It does not import, vendor, or reference Stead code: none is in the repository.
- It does not describe what Stead does; the founder holds that context. The note records only the decision and the mechanics of accession.
- It does not permit a launch claim naming Stead while the accession row above reads "none yet".
