# P01-A staging specimen plan (awaiting the Founder's go)

The packet requires one redacted response specimen per Assist view on staging. Staging (Gate D app-development) has served `main` `b7d39b1` since deploy run `38418556935` / Render `dep-db74fvgm7kps73c0fpg0`. The specimens complement the local query-level and real-MongoDB proof; they do not replace it.

## Why this needs an explicit go

Capturing the specimens needs two actions beyond the authority used so far:
1. **Writes to the staging datastore.** Insert synthetic fixtures: a secret-sentinel user, an owner, a horse, a facility and a ticket. Afterwards, remove them.
2. **Use of a staging platform-role login** (support_admin or super_admin) held in the vault, plus a customer and a Barn Admin login for the denial cases.

## Exact steps proposed

1. **Pin identity.** Record the staging API origin, `GET /api/health/ready`, and the deployed commit, which must be `b7d39b1` or a later named SHA.
2. **Seed fixtures** into the staging database through a reviewed script (dry-run first):
   - users `apg-fx-u-secret`, `apg-fx-u-owner` and `apg-fx-u-cust`, with emails `@fixtures.equinesync.invalid` (undeliverable). Every secret field holds `SENTINEL-<field>-DO-NOT-RETURN`; the rows carry `population: "synthetic"` and `fixture_provenance: "apg_synthetic"`;
   - barn `apg-fx-b-1`, horse `apg-fx-h-1` (trainer = secret user), ticket `apg-fx-t-1`.

   No real person's address. Staging sends real mail, so nothing in this flow sends any message.
3. **Capture**, with the platform login and `reason=APG P01-A staging specimen`:
   - `GET /api/admin/portal/assist/search?q=apg-fx`
   - `/assist/accounts/apg-fx-u-secret`
   - `/assist/horses/apg-fx-h-1`
   - `/assist/facilities/apg-fx-b-1`

   Save each body after redacting the bearer token and request headers. Bodies hold only synthetic data.
4. **Check:**
   - no `SENTINEL-` string in any body;
   - required support fields present;
   - no reason gives 422;
   - the customer login and the Barn Admin login each give 403 on the account view;
   - the audit rows for the reads exist on staging (read back from `/admin/portal/audit-logs`; durable-audit policy remains P01-E).
5. **Clean up.** Delete the fixtures and record before/after counts.
6. **Record** the raw specimens and the check table in `P01-A_STAGING_SPECIMENS_<date>.md` with the SHA, origin and timestamps. Then send it to Codex for review.

No token, password or vault value goes into any evidence or log. Vault values are validated for shape before use and never printed. Staging is not marked verified because CI or a preview passed.
