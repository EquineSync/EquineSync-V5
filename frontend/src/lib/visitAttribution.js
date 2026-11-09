// Founder 14a (9 Nov 2026): a provider visit row names who made it and their practice, as recorded then. The server
// sends `attribution` only with PROVIDER_FEATURES=visit_attribution on; without it the row reads as it always has.
// Unknown parts say so plainly rather than leaving a gap or guessing.
export const PROVIDER_NOT_RECORDED = "Provider not recorded";
export const PRACTICE_NOT_RECORDED = "Practice not recorded";

export function visitBy(row) {
  if (!row?.attribution) return row?.provider_name || null;
  const { name, practice } = row.attribution;
  return `${name || PROVIDER_NOT_RECORDED} · ${practice || PRACTICE_NOT_RECORDED}`;
}
