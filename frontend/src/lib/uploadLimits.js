// FF-31-R012: what a document upload accepts, in words a person can act on.
// Mirrors storage.ALLOWED_MIME["document"] and storage.MAX_BYTES["document"]
// in backend/storage.py; backend/tests/test_upload_limit_messages.py keeps the two in step.
export const DOCUMENT_UPLOAD = {
  accept: "application/pdf,image/jpeg,image/png",
  types: "PDF, JPEG or PNG",
  maxMb: 20,
};

export const documentUploadHint = `${DOCUMENT_UPLOAD.types}, up to ${DOCUMENT_UPLOAD.maxMb} MB`;

// The same words the server uses when it refuses, said before the file is
// saved or sent, so nobody waits on an upload that cannot be accepted.
export function documentFileProblem(file) {
  if (!file) return null;
  if (!DOCUMENT_UPLOAD.accept.split(",").includes(file.type)) {
    return `This file type is not accepted here. Use a ${DOCUMENT_UPLOAD.types} file.`;
  }
  if (!(file.size > 0)) return "This file is empty. Choose the file again.";
  if (file.size > DOCUMENT_UPLOAD.maxMb * 1024 * 1024) {
    const sizeMb = Math.ceil((file.size * 10) / (1024 * 1024)) / 10;
    return `This file is ${sizeMb} MB; files here can be up to ${DOCUMENT_UPLOAD.maxMb} MB.`;
  }
  return null;
}
