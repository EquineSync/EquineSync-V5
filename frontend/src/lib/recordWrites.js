// FF-18-R010 / FF-25-R010: a write names the version it read when the server
// sends one, and a refusal is shown as words, never as an object.
export const versionConfig = (record) => (
  record?.record_version ? { headers: { "If-Match": record.record_version } } : undefined
);

// FF-10-R010: the id a versioned write carries (6 to 128 letters, digits, '-' or '_'). The same write sent again after
// its answer was lost carries the same id, so the server answers it as the first and saves it at most once.
export const newRequestId = () => (globalThis.crypto?.randomUUID?.()
  || `rw-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`);

export const refusalText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};
