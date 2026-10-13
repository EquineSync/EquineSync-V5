# EquineSync Admin — gated build pack

Prepared 13 October 2026. Plan revision: 3. Initial operator and accountable builder: Founder, assisted by AI. Employee access follows later.

## Start here

1. Extract the ZIP into an accessible working folder.
2. Open Codex or Claude Code with access to the intended EquineSync V5 repository. Keep these pack files accessible to that session. If using attachments, supply the introduction prompt and all three planning files together.
3. Copy the complete contents of [the introduction prompt](EquineSync_Admin_Portal_Introduction_Prompt_2026-10-13.md) into the builder session.
4. Let the builder perform APG-00 baseline and scope work. Use the plan's Section 13 reviewer prompt in a separate review session with the resulting requirements, diff, and evidence.
5. Record progress in one canonical working backlog and gate register. Reconcile any newer accepted repository plan or existing progress before importing this dated pack.

## Included assets

| File | Purpose |
|---|---|
| [Introduction prompt](EquineSync_Admin_Portal_Introduction_Prompt_2026-10-13.md) | Copyable instructions to begin APG-00 with Codex or Claude Code. |
| [Build plan](EquineSync_Admin_Portal_Build_Plan_2026-10-13.md) | Complete scope, ten gates, nineteen review checklists, acceptance scenarios, and reusable builder/reviewer/evidence templates. |
| [Build backlog](EquineSync_Admin_Portal_Build_Backlog_2026-10-13.csv) | All 52 tasks with dependencies, acceptance criteria, gate assignments, and tracking fields. |
| [Gate register](EquineSync_Admin_Portal_Gate_Register_2026-10-13.csv) | Ten gate records for prerequisites, required evidence, reviews, acceptance, and release status. |
| `SHA256SUMS.txt` | SHA-256 hashes and exact filenames for the five other pack files. |

The CSV files use UTF-8 with a byte order mark and can be opened in a spreadsheet or read by code. Preserve task/gate identifiers and multiline or quoted values when saving. The plan includes both a gate diagram and a table; Mermaid rendering is optional.

## Starting state and external dependencies

This is a planning and implementation handoff pack. Its tasks are Planned, gates are NOT_STARTED, tests are NOT_RUN, and technical review, acceptance, and release decisions are unrecorded. Packaging checks confirm file integrity, not application behavior or gate completion.

The application repository, live data, credentials, provider configuration, and deployment access are not included. The builder needs access to the intended V5 checkout for source-backed work. Source links in the plan are pinned historical references and may require GitHub access. Reconfirm the actual baseline and relevant findings before implementation.

The pack contains no newly granted production or employee activation authority. Existing explicit authorizations remain applicable within their scope. Founder-only operation and Founder-led AI development are already established assumptions; they do not need to be asked again.

All source references and reusable review/evidence templates needed for the plan are in the build plan. Historical planning drafts and generation scripts are not required to use this pack.

## Integrity check

From inside the extracted pack folder on macOS or Linux, run:

```sh
shasum -a 256 -c SHA256SUMS.txt
```

These hashes describe the distributed starting files. Working copies will legitimately change as implementation progresses; retain the original pack as the dated baseline.
