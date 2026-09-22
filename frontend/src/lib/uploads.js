// Browser-side upload helpers shared by the document surfaces: the backend
// mints a presigned PUT URL; the browser PUTs the bytes straight to storage
// (never through the API) and then confirms with the size and a digest.
import axios from "axios";

export const sha256Hex = async (file) => {
  try {
    const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
    return Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, "0")).join("");
  } catch (_) {
    return null;
  }
};

/** PUT the file to the intent's storage URL. The local dev stub answers
 *  upload_method "STUB" and needs no request. A bare axios call, not the
 *  api client: the presigned URL must not carry the EquineSync bearer token. */
export const putToIntent = async (target, file) => {
  if (!target || target.upload_method === "STUB") return;
  await axios.request({
    url: target.upload_url, method: target.upload_method || "PUT", data: file,
    headers: { "Content-Type": target.mime_type || file.type || "application/octet-stream" },
  });
};
