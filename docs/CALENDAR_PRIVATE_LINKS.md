# Private calendar link operations

## Activation

Private links require both `calendar_import` and `calendar_private_links` in the service’s comma-separated `TRAINING_FEATURES`. Activation requires a separate founder decision. Before activation, the lead verifies that the published Privacy text covers encrypted storage, disconnect, inactivity expiry and the retention period for backup copies. The founder and lead provision the staging key in the service’s secret store. Each environment uses its own keyring. [Lead’s decision](https://github.com/EquineSync/EquineSync-V5/issues/1589#issuecomment-7074440879)

## Key rotation

`CALENDAR_LINK_KEYRING_JSON` maps key IDs to base64-encoded 32-byte keys. `CALENDAR_LINK_ACTIVE_KEY_ID` selects the key used for new writes. Distribute the expanded keyring to all instances before switching the active ID. Once all writers use the new ID, run `core.calendar_link_connections.rotate_envelopes(db)` in the approved environment. Review the returned counts. Investigate unreadable records and recheck rows superseded by concurrent changes. Verify that no live envelope refers to the old key and account for backups that still need it before retiring it. Record counts only.

## Inactivity expiry

The `calendar_link_expiry` worker runs its first pass at startup and repeats 24 hours after each pass finishes. Each pass checks both calendar features before touching storage. A successful preview or confirmed import renews the twelve-calendar-month deadline. A failed fetch leaves it in place. When a connection expires, the sweep removes its saved credential and queues an in-app notice to the person who saved it. The supplier can add the link again. [Founder’s CAL-10 decision](https://github.com/EquineSync/EquineSync-V5/issues/1589#issuecomment-7074478853)

The startup job listing reports whether the worker was scheduled. The worker can be scheduled while calendar features are off. To suppress the worker entirely for a restore or isolated run, set `DISABLE_CALENDAR_LINK_EXPIRY=true` before starting the process. With the worker running, a failed preparation, failed sweep, or pass reporting row errors increments `job_failures.calendar_link_expiry` on `/api/health/ready`. A policy-held notice does not increment that counter. The next scheduled pass retries outstanding work.
