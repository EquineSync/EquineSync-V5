# R-465-M01 independent delta review

Exact source: `3a6fdd83db6c1dc2705bbb929cb3451a2e45c82a` at `/private/tmp/equinesync-pr465-3a6fdd8/source`, compared with `50ceec4`. Reviewer-only; builder sources untouched.

**Disposition: R-465-M01 resolved for the three reported entry points. No additional blocking route issue found in this focused delta review.** This is not overall PR approval.

## Source checks

- `backend/core/privileged_session.py:126-127` puts both direct messaging operations in the sensitive-action inventory; `:170` includes the SMS editor alias. `:190-191` retains the named own-device push exception.
- `backend/notifications.py:897-901` enforces the allowed platform role and then explicit fresh step-up before the SMS provider dispatch (`:916-920`). This handler is also the callback installed into the editor route at `:1173`.
- `backend/notifications.py:1166-1169` enforces role and fresh step-up before calling the global dispatcher.
- `backend/core/notification_editor_commands.py:84-86` invokes the same protected SMS callback. Client `fresh_confirmed` remains an additional explicit-send requirement; it cannot replace step-up.
- `backend/core/recovery_notifications.py:19` authorizes the editor platform role. On an alias request, the role gate's central enforcement now sees the alias inventory; on a hypothetical unlisted caller the handler's own explicit check remains effective.
- `backend/notifications.py:1083-1096` retains the push exception's privileged-session gate and selects an enabled token only for the requesting user's ID.
- Searches of `sms_proof_send`, `manual_drain`, `notification_sms_proof` and `drain_once` found no additional public shared-entry bypass. The dispatcher loop's internal `drain_once` call is scheduled system work, not a platform-user route.

## Independent measurements

`route_stepup_probe.py` adapts the previous review's seven-case proof and adds seven checks. All **14 assertions/cases passed** at this head:

1. Eleven-minute step-up: direct SMS, direct drain, SMS editor alias and a protected control all return 403 `step_up_required`, with zero provider/drain/control effects.
2. Bare session: both direct paths and the editor alias return 403 `no_session`, with zero effects.
3. Fresh step-up: both direct paths and the editor alias each reach exactly one synthetic effect.
4. Direct handler calls evaluated on an unlisted caller path still reject a stale step-up; these isolate the explicit handler gate from central path matching.
5. Own-device push rejects a bare session but accepts a privileged session whose step-up is stale; with another user's token also present, only the caller's token is selected.

The probe uses the real notification router, editor registration, permission gate and privileged-session evaluation over a synthetic actor and in-memory collections. Actual sign-in/JWT dependencies, database persistence and provider delivery are not exercised. Provider/drain operations are counters. No application lifespan. Socket/process fence recorded **zero attempts**.

Repository source guard PD-18: **1 passed**, 2.12 seconds. Repository conftest excluded; zero external-I/O attempts. PD-19 and PD-27 were inspected but not executed because they require the shared real-database fixtures; the independent route probe above provides bounded behavioral evidence without claiming their execution.

Supplemental `test_sms_notifications.py` + `test_notification_dispatcher_crash_survival.py`: pytest reports **22 passed**, 1.51 seconds, but the isolation wrapper records one blocked `socket.getaddrinfo` attempt and exits 90. This is **not a clean isolated run** and must not be presented as one. No connection or provider action was permitted. The clean targeted proof and source guard do not rely on this supplemental result.

## Reproduce

Use the project's existing Python environment read-only:

```text
/Users/rianray/EquineSync-V5/.venv/bin/python route_stepup_probe.py
/Users/rianray/EquineSync-V5/.venv/bin/python run_isolated_pytest.py /private/tmp/equinesync-pr465-3a6fdd8/source tests/test_privileged_session_p01d.py::test_pd18_every_platform_gate_enforces_the_session_and_every_sensitive_action_enforces_step_up
```

Artifacts: probe source/output, source-guard log, supplemental regression log and fenced runner are retained beside this record. These results establish local route behavior, not staging verification, production authorization or packet acceptance.
