// FF-18-R010 / FF-25-R010: a write names the version it read when the server
// sends one, and a refusal is shown as words, never as an object.
export const versionConfig = (record) => (
  record?.record_version ? { headers: { "If-Match": record.record_version } } : undefined
);

// FF-10-R010: the id a versioned write carries (6 to 128 letters, digits, '-' or '_'). The same write sent again after
// its answer was lost carries the same id, so the server answers it as the first and saves it at most once.
export const newRequestId = () => (globalThis.crypto?.randomUUID?.()
  || `rw-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`);

// A message sent once per request id: whether this failure may have stored it. A refusal, or a send known to have stored
// nothing, spends the id, so the next try carries a new one. With no answer, a server error, or an earlier try still
// being settled, the next try carries the same id, so it is stored at most once.
const NOT_STORED = new Set(["message_not_sent", "attachment_busy"]);
export const mayHaveSent = (err) => {
  const status = err?.response?.status;
  const code = err?.response?.data?.detail?.code;
  if (code === "command_pending") return true;
  const refused = status >= 400 && status < 500 && ![408, 429].includes(status);
  return !refused && !NOT_STORED.has(code);
};
export const SEND_UNCONFIRMED = "We could not confirm that. Try again; it will not be sent twice.";

export const refusalText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};
