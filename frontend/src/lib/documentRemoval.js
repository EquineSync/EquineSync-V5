// What removing (or archiving) a document really does, in words true today (FF-31-R008).
//
// Facts, checked against main on 9 Nov 2026 (Reliability's note of 27 Oct):
// - DELETE on a horse or provider document only sets archived_at; the record and the file stay where they are.
// - The retention job deletes an archived document no sooner than 30 days later (SOFT_DELETE_RECOVERY_DAYS), and
//   only once the founder turns RETENTION_JOB_APPLY on, so the copy says "at least 30 days", never "after 30 days".
// - Backup tails differ before and after Promotion 75's P1/P3, so the copy names no backup period.
// - Read and share links last 15 minutes (READ_TTL_MINUTES in core/horse_documents.py and core/provider_documents.py).
//   A signed storage link (a read, or a storage-backed share) is handed out whole and works until it expires. A share
//   link the API serves (a protected copy, or a withheld filename) reads the document each time, so it stops as soon as
//   the document is removed. So the copy says a link "may still work", never that it "keeps working" (FF-31-R008 C4).
// - Downloaded, emailed or printed copies are outside EquineSync.
// Change this text in an ordinary PR when those facts change.
export const DOCUMENT_REMOVAL_NOTICE = [
  "It will no longer appear in EquineSync.",
  "We keep removed documents for at least 30 days before deleting them under our retention schedule. Backup copies kept for disaster recovery may hold it for a limited time after that, and are used only to restore service.",
  "A link already opened or shared may still work for up to 15 minutes. Copies already downloaded, sent or shared outside EquineSync are not affected.",
];

export const removedToast = (verb) =>
  `${verb === "Archive" ? "Archived" : "Removed"}. This document no longer appears in EquineSync.`;
