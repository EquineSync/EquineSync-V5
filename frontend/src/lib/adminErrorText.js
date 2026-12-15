// The line an admin screen draws when the server refuses a request.
//
// A FastAPI `detail` is a string, an object ({code, message, ...}) or an array
// (a 422 validation list). The admin pages used to put whatever arrived straight
// onto the page. React cannot draw an object or an array, so most of them failed
// instead of showing the refusal, and two showed "[object Object]". This turns
// any detail into text:
//
//   a code the caller names   -> the caller's own words for it
//   a string                  -> the string
//   an object with a message  -> its message
//   anything else             -> the page's fallback
//
// It never returns the HTTP client's own message ("Request failed with status
// code 503"), which tells the reader nothing.

export const AUDIT_UNAVAILABLE = "audit_unavailable";

// A read the server refuses because the record of the view could not be saved
// (core/audit.py, AuditUnavailable). The server's own sentence was written for
// actions ("so it was not performed"), which is wrong for a list or a detail.
// The four Assist reads and the reads in backend/core/audit_policy.py's
// _D08A_FAIL_CLOSED_READS (the portal reads, the admin editor sources, and the
// billing and retention reads, the KYC roster and account among them) are
// refused this way; the other reads that use these words do not refuse on a
// lost audit row yet.
export const READ_NOT_SHOWN =
  "Not shown. The record of this view could not be saved, so nothing was returned. Try again in a moment.";
export const EXPORT_NOT_MADE =
  "Not exported. The record of this export could not be saved, so no file was produced. Try again in a moment.";
// A receipt check that was refused says nothing about the change itself, which stays held.
// Used by hooks/useRegisteredEditor.js, which every registered editor shares, not only the admin ones.
export const RECEIPT_NOT_RETURNED =
  "The receipt was not returned: the record of this check could not be saved. Your change stays held. Check again in a moment.";

export const READ_WORDS = Object.freeze({ [AUDIT_UNAVAILABLE]: READ_NOT_SHOWN });
export const EXPORT_WORDS = Object.freeze({ [AUDIT_UNAVAILABLE]: EXPORT_NOT_MADE });

const text = (value) => (typeof value === "string" && value.trim() ? value : null);

export function detailText(detail, fallback, words) {
  if (typeof detail === "string") return text(detail) || fallback;
  if (!detail || typeof detail !== "object" || Array.isArray(detail)) return fallback;
  const named = words && typeof detail.code === "string" && Object.prototype.hasOwnProperty.call(words, detail.code)
    ? text(words[detail.code]) : null;
  return named || text(detail.message) || fallback;
}

// For an action: an object's message is the server's own account of what happened.
export const adminErrorText = (error, fallback, words) => detailText(error?.response?.data?.detail, fallback, words);

// For a list or a detail: a refused audit record gets the read's words.
export const adminReadError = (error, fallback) => adminErrorText(error, fallback, READ_WORDS);

export const isAuditUnavailable = (error) => error?.response?.data?.detail?.code === AUDIT_UNAVAILABLE;
