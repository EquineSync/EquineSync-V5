// What a refused request said, for a screen to show.
//
// A request that asks for a file (responseType "blob": lib/openProtectedFile, a report download) is handed its
// refusal's body as a Blob too, so `err.response.data.detail` is undefined there and the server's words are lost
// unless the Blob is read. Any other request is handed the body already parsed. readRefusal reads either:
//
//   { "detail": "<sentence>" }                        -> { sentence }         a route's own refusal
//   { "detail": { "code": "...", "message": "..." } } -> { code, message }    core/input_recovery.fail and the like
//   anything else                                     -> nothing              the caller says its own sentence
//
// "Anything else" is a body that is not JSON (a gateway's page, "Internal Server Error"), JSON of another shape (a
// 422's list of fields), a body still a string, no body, or no answer at all. The text of such a body is never
// returned, so a screen cannot put a page of HTML in front of the reader.
//
// The answer always has the same three keys, each a non-empty string or null, and the promise never rejects.

const NOTHING = Object.freeze({ sentence: null, code: null, message: null });
const words = (value) => (typeof value === "string" && value.trim() ? value : null);

// Blob.text() where the browser has it, else FileReader (older engines and the test DOM).
function blobText(blob) {
  if (typeof blob.text === "function") return blob.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob);
  });
}

function fromBody(body) {
  const detail = body && typeof body === "object" ? body.detail : undefined;
  const sentence = words(detail);
  if (sentence) return { sentence, code: null, message: null };
  if (!detail || typeof detail !== "object" || Array.isArray(detail)) return NOTHING;
  const code = words(detail.code);
  const message = words(detail.message);
  return code || message ? { sentence: null, code, message } : NOTHING;
}

export async function readRefusal(err) {
  const body = err?.response?.data;
  if (typeof Blob === "undefined" || !(body instanceof Blob)) return fromBody(body);
  try { return fromBody(JSON.parse(await blobText(body))); } catch { return NOTHING; }
}
