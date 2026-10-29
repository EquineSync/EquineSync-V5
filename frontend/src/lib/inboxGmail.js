// FF-05-R009 Gmail inbox import (docs/INBOX_GMAIL_IMPORT.md). The server decides
// whether the feature is on; these helpers only shape what the page sends.
import { api } from "./api";

export const INBOX_HOME = "/settings/inbox/gmail";
export const INBOX_CALLBACK = "/settings/inbox/gmail/callback";

// The AI source types an imported email part may become (owning-workspace types are refused server-side too).
export const IMPORT_TYPES = [
  ["invoice", "Supplier invoice or receipt"],
  ["service_invoice", "Service provider invoice"],
  ["care_evidence", "Care record"],
  ["photo_inventory", "Room or shelf photo"],
  ["training_note", "Training note"],
  ["lesson_schedule", "Lesson schedule"],
];

export const PAUSE_REASONS = {
  principal_not_current: "your account is not active",
  role_not_allowed: "your role in that barn can't create AI drafts",
  barn_membership_ended: "you're no longer a member of the barn you turned it on in",
  needs_reconnect: "Google no longer accepts the connection",
  repeated_failure: "it failed seven runs in a row",
};

export function parseSenders(text) {
  return (text || "").split(/[\s,;]+/).map((s) => s.trim()).filter(Boolean);
}

// Never throws: an unknown answer means the feature is not offered.
export async function inboxCapabilities() {
  try {
    const { data } = await api.get("/inbox/gmail/capabilities");
    return data && typeof data === "object" && typeof data.available === "boolean" ? data : null;
  } catch (_) {
    return null;
  }
}

// Stable per part and per source, so a retried request is recognised by the server as the same attempt.
export const importRequestId = (messageId, partId) => `imp-${messageId}-${partId || "body"}`.slice(0, 128);
// A new attempt number gives a new key, so a draft that failed can be tried again.
export const draftKey = (sourceId, attempt = 0) => `inbox-${attempt}-${sourceId}`.replace(/[^A-Za-z0-9_-]/g, "-").slice(0, 100);
export const FAILED_DRAFT = new Set(["extraction_failed", "extraction_outcome_unknown"]);
export const typeLabel = (value) => (IMPORT_TYPES.find(([v]) => v === value) || [value, value])[1];

export function errorText(error, fallback) {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail.message === "string") return detail.message;
  return fallback;
}

export const formatSize = (bytes) => (bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB`
  : bytes >= 1024 ? `${Math.round(bytes / 1024)} KB` : `${bytes || 0} bytes`);
