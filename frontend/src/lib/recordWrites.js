// FF-18-R010 / FF-25-R010: a write names the version it read when the server
// sends one, and a refusal is shown as words, never as an object.
export const versionConfig = (record) => (
  record?.record_version ? { headers: { "If-Match": record.record_version } } : undefined
);

export const refusalText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};
