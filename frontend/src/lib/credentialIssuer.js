// FF-02-R003 (a): a claim a service provider's sign-up made (source "signup") names no licensing authority, since
// sign-up asks only for the number; the reviewer records it when deciding (core/provider_credentials.claim_from_signup).
export const ISSUER_NOT_GIVEN = "Not given at sign-up";

export const issuerText = (row) =>
  (typeof row?.issuer === "string" && row.issuer.trim()) || (row?.source === "signup" ? ISSUER_NOT_GIVEN : null);

export const namesNoIssuer = (row) => !(typeof row?.issuer === "string" && row.issuer.trim());
