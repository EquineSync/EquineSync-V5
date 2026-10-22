# Bounded exact-head regressions

Source: c81f9186a1fd7a1bb5c3a1db2c6460ef49aded79, tracked clean.

Command:
```sh
/Users/rianray/EquineSync-V5/.venv/bin/python run_isolated_pytest.py /private/tmp/equinesync-pr465-c81f918/source tests/test_password_reset_sessions.py tests/test_reset_session_routes.py tests/test_service_register_and_stead.py tests/test_privileged_session_p01d.py::test_pd18_every_platform_gate_enforces_the_session_and_every_sensitive_action_enforces_step_up -k 'not accession_cli'
```

81 passed, 1 deselected. The subprocess-using accession CLI guard was deliberately deselected under the process fence. Shared conftest and application lifespan were excluded; all stores are synthetic. No network or child-process attempts were made. This does not claim the full P01-D live-Mongo suite, full backend suite, or deployment verification. The separate 9-case fault probes bring this review's current-head backend total to 90 passing checks.
