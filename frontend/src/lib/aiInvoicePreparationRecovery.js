import { ProtectedDraftSession } from "./protectedDraftJournal";

export const INVOICE_PREPARATION_VERSION = "billing-ai-draft-bridge-v1";

// Migrate the legacy shared input slot without deleting its encrypted copies.
// A conflicting destination is never replaced by a last-arrival winner.
export async function keepInvoicePreparation({ value, userId, barnId, api, isCurrent, journal }) {
  if (!value?.preparationId || value.pendingConfirmation || !isCurrent()) throw new Error("This preparation cannot be switched yet.");
  const snapshot = JSON.parse(JSON.stringify(value));
  const session = new ProtectedDraftSession({ api, ...(journal ? { journal } : {}) });
  try {
    const result = await session.open({ adapter: "ai_invoice_preparation", subject_id: null,
      record_id: snapshot.preparationId, source_version: INVOICE_PREPARATION_VERSION }, userId, barnId);
    if (!isCurrent() || !result || result.conflict || result.completed || session.locked || session.conflicted) throw new Error("Private recovery needs attention.");
    if (result.restored && JSON.stringify(result.value) !== JSON.stringify(snapshot)) throw new Error("Separate private input is retained for this preparation. Resume it before switching.");
    await session.write(snapshot);
    if (!isCurrent()) throw new Error("The active account changed.");
    await session.synchronize();
    if (!isCurrent()) throw new Error("The active account changed.");
    return true;
  } finally { await session.seal(); }
}
