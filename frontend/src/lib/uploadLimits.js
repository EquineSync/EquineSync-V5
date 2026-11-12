// FF-31-R012: what a document upload accepts, in words a person can act on.
// Mirrors storage.ALLOWED_MIME["document"] and storage.MAX_BYTES["document"]
// in backend/storage.py; backend/tests/test_upload_limit_messages.py keeps the two in step.
export const DOCUMENT_UPLOAD = {
  accept: "application/pdf,image/jpeg,image/png",
  types: "PDF, JPEG or PNG",
  maxMb: 20,
};

export const documentUploadHint = `${DOCUMENT_UPLOAD.types}, up to ${DOCUMENT_UPLOAD.maxMb} MB`;

const TYPE_BY_EXTENSION = { pdf: "application/pdf", jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png" };

// The file's type, or, when the browser gives none (some scanners, cloud
// pickers and Android providers), the type its name says. For uploads that
// send the type themselves; a file kept privately records the browser's type.
export function documentFileType(file) {
  if (file?.type) return file.type;
  const extension = String(file?.name || "").split(".").pop().toLowerCase();
  return TYPE_BY_EXTENSION[extension] || "";
}

// The same words the server uses when it refuses, said before the file is
// saved or sent, so nobody waits on an upload that cannot be accepted.
export function documentFileProblem(file, type = file?.type) {
  if (!file) return null;
  if (!DOCUMENT_UPLOAD.accept.split(",").includes(type)) {
    return `This file type is not accepted here. Use a ${DOCUMENT_UPLOAD.types} file.`;
  }
  if (!(file.size > 0)) return "This file is empty. Choose the file again.";
  if (file.size > DOCUMENT_UPLOAD.maxMb * 1024 * 1024) {
    const sizeMb = Math.ceil((file.size * 10) / (1024 * 1024)) / 10;
    return `This file is ${sizeMb} MB; files here can be up to ${DOCUMENT_UPLOAD.maxMb} MB.`;
  }
  return null;
}

// FF-31-R004: what was stored, shown as stored. The filename, type and size
// are the upload's own record, not anything read from the file's contents.
const TYPE_LABEL = { "application/pdf": "PDF", "image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WebP", "image/heic": "HEIC" };

export function fileTypeLabel(mime) {
  const clean = String(mime || "").split(";")[0].trim().toLowerCase();
  return TYPE_LABEL[clean] || clean || null;
}

export function formatFileSize(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return null;
  if (n >= 1024 * 1024) return `${Math.round((n * 10) / (1024 * 1024)) / 10} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} bytes`;
}

export const storedFileFacts = (doc) =>
  [doc?.filename, fileTypeLabel(doc?.mime_type), formatFileSize(doc?.byte_size)].filter(Boolean).join(" · ");
