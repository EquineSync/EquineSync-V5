# PR 417 frontend and records review

Reviewed head: `6af0294ba1f31c49629b1347c0404abae04a4937`.
Base: `353c20005d5664adb0d462a5310ad194e2ce3951`.
No source, Git, provider or staging mutations were performed.

## Concrete findings

### P2: Render the newly nullable integration counters as unavailable

`frontend/src/pages/admin/AdminIntegrations.jsx:125-135` and
`frontend/src/pages/admin/AdminIntegrationDrawer.jsx:115-131` still render
`stale_count`, `retry_count` and `pending_email_count` directly. The new API
contract deliberately returns null for failed reads. React therefore renders
empty value cells on query failures, even though the label remains. In the
drawer an unavailable aggregate only says “unavailable” without naming the
failed read, so the blank counter cannot be distinguished from an absent value.

Use the same explicit unavailable display used by KPI/report metrics, while
preserving genuine zero. Cover list and drawer null and zero counters. The
recent-processing null collection likewise disappears; consider making that
failure explicit instead of hiding the section.

Independent reproduction: `frontend_contract_probe.cjs` compiles the exact
source with Babel and renders it with React SSR with received synthetic
payload state injected. The output JSON has empty strings for all four
checked list/drawer count cells. This is component rendering evidence, not
browser, networking, or provider evidence.

### P2: Surface report data-through metadata and complete coverage

`frontend/src/pages/admin/AdminReports.jsx:66-82` adds per-card metadata only
for partial results and omits `_data_through` entirely. All three backend
report responses now supply it; no frontend line reads it. A successful or
partial report consequently has no visible as-of time, contrary to the packet
acceptance criterion at `PACKET_P01-G_ADM-009.md:24-27` and ADM-009's backlog.
The full coverage disappears too. `AdminKpiCards.jsx:172-175` similarly shows
only the timestamp, not complete coverage, on successful results.

Render each report's returned data-through and coverage for both full and
partial results, with unknown/unavailable treatment if the relevant timestamp
is missing. Use each report's own metadata, not a new client-render timestamp.
Tests should include distinct report timestamps and full/partial coverage.
The existing Jest report fixture supplies `_data_through` without asserting it.

Independent SSR reproduction confirms partial coverage appears, but no data-
through label or timestamp and no full-card coverage occurs in the output.

## Records and boundaries

- ADM-009 remains In progress, technical review pending, Founder acceptance
  NOT_RECORDED; APG-01 stays open. No false completion/release grant found.
- No-staging and synthetic-preview limits are correctly stated.
- The P01-C status text in HANDOFF is stale but inherited; #416 is explicitly
  responsible for that reconciliation, so it is not a new P01-G finding.
- Optional records tidy-up: HANDOFF's new next-action 3 lists P01-D/E/F as
  remaining packets but omits P01-H, which remains in APG-00_FIXTURES section 3
  and in the next line's D-02 dependency mapping. Keep the dependency inventory
  consistent when reconciling records.

## Probe files

- `frontend_contract_probe.cjs`: repeatable read-only source-render probe.
- `frontend_contract_probe.json`: concise results.
- `frontend_contract_probe.html.txt`: rendered source evidence.

The parent reviewer separately owns full Jest/build and rendered-browser
checks. This note makes no claim that those have passed.
