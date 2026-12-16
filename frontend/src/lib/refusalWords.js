// The server's own words for something it wouldn't take as sent (a 422): they say what to put right. A body the server
// can't read at all is answered with a list, not words, and gets the fallback. Never for a 403 or 404, whose reason is
// not the reader's to see.
export const refusalWords = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" && detail.trim() ? detail : fallback;
};
