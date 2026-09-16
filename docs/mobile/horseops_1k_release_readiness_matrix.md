# HorseOps-1K release readiness matrix (V5, 12 Sep 2026)

Evidence-only. One row per locked HorseOps phase, the boundary it holds, and where V5 pins it.

| Phase | Scope | Boundary held | Pinned by |
| --- | --- | --- | --- |
| HorseOps-1A | Care ledger model and staff sections | staff sections are staff-only; owner projection fail-closed (an unconfigured visibility policy shows nothing) | `backend/tests/test_horse_ledger*.py`, `frontend/src/pages/CareLedgerTab.jsx` |
| HorseOps-1B | Owner visibility policy and templates | owner projection fail-closed; policy versioned | `backend/core/horse_ledger*.py` |
| HorseOps-1C | Daily checks | any same-barn staff role records a check; owners see status, never the raw daily-check payload | `frontend/src/pages/CareLedgerTab.jsx` |
| HorseOps-1D | Alerts | owners see severity and summary only; alert triggers stay internal | `backend/routes/horse_ledger*.py` |
| HorseOps-1E | History and audit | audit emits field paths only, never before/after values of private sections | `backend/core/audit*.py` |
| HorseOps-1F | Owner requests | owner request contract carries type, contact preference, message; no staff notes | `frontend/src/pages/OwnerCareLedger.jsx` |
| HorseOps-1G | Ledger access grants | grants are id-based and revocable; zero operational artifact leaves the barn | `frontend/src/components/HorseLedgerAccessPanel.jsx` |
| HorseOps-1H | Platform admin projection | summary-only: counts, severity totals, visibility policy state | `backend/routes/admin_portal/horses.py`, `frontend/src/pages/admin/AdminHorses.jsx` |
| HorseOps-1I | Field readiness | field-only page behind the platform role group, in no daily navigation | `frontend/src/pages/MobileReadiness.jsx` |
| HorseOps-1J | Mobile evidence closure | evidence-only: six 390x844 screenshots, test accounts only | `docs/mobile/horseops_1j_screenshots/`, `PHASE_HORSEOPS_1J_README.md` |

Status on 12 Sep 2026: every row pinned at source; the 1J screenshots captured on the V5 build.
No launch, store, pilot, or native release approval is implied by this matrix.
