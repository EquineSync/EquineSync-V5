# Gate 2: trainer and provider promise plan (V5 reference)

V5 reference for the wording rules the trainer and service-provider surfaces follow while an
account is pending review. Ported from the V4 Gate 2 plan and re-verified against the V5
source on 11 Sep 2026. It carries no production launch authority: launch authority stays with
the founder's gate decisions and the readiness rubric (`docs/READINESS_EVALUATION_RUBRIC.md`).

## The promise

Trainer, barn-owner, and service-provider sign-ups remain pending-review at launch
(FD-2026-09-09-07). Until review completes, every surface those accounts see must describe
what is available now and name what unlocks after review. Nothing may imply a live directory,
a verified network, or full workflow access that the account does not yet have.

## TP-1 and TP-2 Execution Notes

- **TP-1, review posture.** The trainer intake shell (`function TrainerHome` in
  `frontend/src/pages/RoleIntake.jsx`) renders `data-testid="trainer-review-posture"`: the
  account is under review, intake can be completed now, and the Trainer Workspace at
  `/trainer/operating-center` unlocks after review and workspace connection. The pending-review
  banner in `frontend/src/components/AppShell.jsx` says: "Complete your trainer intake while
  EquineSync reviews your profile. Approved assigned-work context unlocks after review and
  workspace connection."
- **TP-2, operating summary.** The shell renders `data-testid="trainer-operating-summary"`
  from the intake profile only. The sign-up card for the trainer path
  (`frontend/src/pages/Signup.jsx`) promises "profile review, trainer intake, and approved
  assigned-work visibility" and nothing wider.
- **Forbidden copy** on these surfaces: "full directory experience"; "client, horse, lesson,
  and program tools"; "Verified equestrian network"; and the split brand spelling "Equine Sync"
  (the product is EquineSync).
- **Service providers** follow the same rule through the provider dashboard
  (`frontend/src/features/dashboards/ServiceProviderDashboard.jsx`), which reads only
  `/service-provider/*` endpoints and shows locked Premium capabilities as locked
  (`docs/SERVICE_PROVIDER_PREMIUM_READINESS.md`).

## Authority

This plan describes copy and posture. It grants no production launch authority, approves no
account, and changes no backend route, schema, permission, or privacy behavior. Review
decisions belong to the founder and the EquineSync Admin review queue.

## Where it is pinned

`backend/tests/test_build_next_13g_trainer_intake_shell.py::test_tp1_tp2_trainer_review_posture_and_operating_summary_are_truthful`
reads the shell, the sign-up card, the app shell banner, and this plan.
