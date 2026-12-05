# Private calendar link operations

## Activation

Activation requires a separate founder decision. Before activation, the lead verifies that the published Privacy text covers encrypted storage, disconnect, inactivity expiry and the retention period for backup copies. The founder and lead provision the staging key in the service’s secret store. Each environment uses its own keyring. [Lead’s decision](https://github.com/EquineSync/EquineSync-V5/issues/1589#issuecomment-7074440879)

Before enabling private imports, verify `CALENDAR_LINK_RETENTION_ENABLED=true` in the effective environment, keep `DISABLE_CALENDAR_LINK_EXPIRY` unset or false, and confirm that the startup job listing shows `calendar_link_expiry` on. Check readiness for failures in its startup pass. Private imports also require both `calendar_import` and `calendar_private_links` in the service’s comma-separated `TRAINING_FEATURES`. File import requires only `calendar_import`.

## Key rotation

`CALENDAR_LINK_KEYRING_JSON` maps key IDs to base64-encoded 32-byte keys. `CALENDAR_LINK_ACTIVE_KEY_ID` selects the key used for new writes. Distribute the expanded keyring to all instances before switching the active ID. Once all writers use the new ID, run `core.calendar_link_connections.rotate_envelopes(db)` in the approved environment. Review the returned counts. Investigate unreadable records and recheck rows superseded by concurrent changes. Verify that no live envelope refers to the old key and account for backups that still need it before retiring it. Record counts only.

## Inactivity expiry

The `calendar_link_expiry` worker checks retention at startup and 24 hours after each pass finishes. Retention defaults to off. When enabled, the worker prepares the indexes, removes due credentials and retries owed in-app notices for their suppliers. A successful preview or confirmed import renews the twelve-calendar-month deadline. A failed fetch leaves it in place. [Founder’s CAL-10 decision](https://github.com/EquineSync/EquineSync-V5/issues/1589#issuecomment-7074478853)

On `/api/health/ready`, `job_failures.calendar_link_expiry` counts failed preparations, failed sweeps and passes reporting row errors. An unavailable notice writer leaves work for the next pass. A definitive policy hold clears the obligation without recording a delivery.

## Rollback and restore

For a public rollback, remove both `calendar_import` and `calendar_private_links` from `TRAINING_FEATURES`, preserving unrelated tokens. Keep `CALENDAR_LINK_RETENTION_ENABLED=true` and the expiry job running across restarts. In Lessons, the current supplier or target trainer can choose an eligible link by its public ID and confirm disconnect. An admin, barn manager or barn owner at that barn can also remove it. Removal and expiry work without encryption keys or a provider fetch.

Before turning retention off, verify that both `calendar_link_connections` and `calendar_link_expiry_notices` have zero documents in the target database. Record only the counts. For an isolated restore target, keep retention and both public tokens off and set `DISABLE_CALENDAR_LINK_EXPIRY=true` before startup. Run the restore preflight against that target. [Staging rehearsal runbook](STAGING_REHEARSAL_RUNBOOK.md)
