// #1588: the disclaimer a person agrees to before a page shows them the emergency vet Authorization Record. The server
// says which text is due and records each agreement (backend/core/vet_authorization_disclaimer.py): the full text the
// first time, the short notice every 30 days, the full text again after 180 days.
import { api } from "./api";

export const DISCLAIMER_PATH = "/emergency-authorization/disclaimer";

// A reply that doesn't say what is due (an API from before this, a damaged reply) is not read as "nothing due": the
// caller treats it as a failed read and keeps the record hidden.
export const readable = (data) => Boolean(data) && typeof data === "object" && typeof data.version === "string" && (
  data.due === null || (["full", "short"].includes(data.due) && Array.isArray(data.paragraphs) && data.paragraphs.length > 0
    && data.paragraphs.every((p) => typeof p === "string") && typeof data.text_sha256 === "string"));

const checked = (r) => {
  if (!readable(r?.data)) throw new Error("The disclaimer reply could not be read.");
  return r.data;
};

export const readDisclaimer = () => api.get(DISCLAIMER_PATH).then(checked);

// The text agreed to is named as it was shown (its version and hash), so a page showing other words is refused.
export const agreeToDisclaimer = (shown) => api.post(`${DISCLAIMER_PATH}/agree`, {
  kind: shown.due, version: shown.version, text_sha256: shown.text_sha256, agreed: true,
}).then(checked);

// The server refused because the text shown is no longer the text due (it changed, or the full text is due again).
export const textChanged = (err) => ["disclaimer_changed", "full_disclaimer_due"].includes(err?.response?.data?.detail?.code);
