// FF-11-R005 (#1615; lead CQ10, #1700): an owner update is published, or approved, exactly as the publisher saw it.
// The publication preview shows the exact owner-facing copy and who will read it; publishing sends back that copy, its
// version and those readers under one request id, so a retry of the same publish replays it rather than sending again,
// and anything changed since the preview is refused until it is reviewed again.
import React from "react";

export function newRequestId() {
  const random = typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  return `pub-${random}`.replace(/[^A-Za-z0-9_-]/g, "").slice(0, 120);
}

export async function loadPublication(api, updateId, requestContext) {
  const { data } = await api.get(`/owner-updates/${updateId}/publication-preview`, requestContext);
  return { ...data, request_id: newRequestId() };
}

export function asReviewed(shown) {
  return { request_id: shown.request_id, reviewed_version: shown.reviewed_version, body: shown.body,
    audience_user_ids: shown.audience_user_ids };
}

// An internal note has no owner reader: it is never headed, or reported, as something the owner reads (B12 review F).
const internalNote = (shown) => Boolean(shown?.visibility) && shown.visibility !== "owner_facing";

// An owner-facing update no one reads yet is not headed, or reported, as read by the owner (#1888, review of the successor).
const noReaders = (shown) => !internalNote(shown) && !shown?.audience?.length;
// #1888, the lead's review of 93696836 (item 3) and the B12 recheck (correction 3): `audience` names only who can read
// the update now; `audience_user_ids` are who it is published to. Readers recorded but none able to read it now (a
// suspended account, a role that reads no owner updates) are not "no one reads this horse's updates yet".
const noneNow = (shown) => noReaders(shown) && shown?.audience_user_ids?.length > 0;
const names = (people) => people.map((person) => person.name).join(", ");

export function audienceLine(shown) {
  if (internalNote(shown)) return "An internal note: no owner reads it.";
  if (shown?.audience?.length) return `Read by: ${names(shown.audience)}`;
  return noneNow(shown) ? "No one can read this update now." : "No one reads this horse's updates yet.";
}

// The notice after publishing names who can read the update now, as the publication's answer gives them (item 3; a
// reader suspended or reactivated since the preview), and never says "to the owner" by itself (CodeRabbit r4866141608).
// An answer that names no one says only what was done.
export function publishedNotice(shown, verb, answer) {
  if (internalNote(shown)) return `${verb === "approve" ? "Approved" : "Published"} as an internal note. No owner reads it.`;
  const head = verb === "approve" ? "Approved & published" : "Published";
  const readers = Array.isArray(answer?.audience) ? answer.audience : null;
  if (!readers) return `${head}.`;
  if (readers.length) return `${head}. Read by: ${names(readers)}.`;
  const recorded = Array.isArray(answer?.audience_user_ids) ? answer.audience_user_ids : shown?.audience_user_ids;
  return recorded?.length ? `${head}. No one can read it now, so no one was told.`
    : `${head}. No one reads this horse's updates yet, so no one was told.`;
}

// Item 6: a publish or approve whose answer never came (no response, or a server error) has an unknown result. The
// update is read to find out; while it is not published, confirming again sends the same request (its request id),
// which the server answers with the publication it already made rather than publishing twice.
export const answerLost = (error) => !error?.response || error.response.status >= 500;
const AGAIN = "Confirm again to send the same request; it cannot be published twice.";
export async function checkLostAnswer(api, updateId, requestContext, verb) {
  try {
    const { data } = await api.get(`/owner-updates/${updateId}`, requestContext);
    if (data?.status === "published") {
      return { published: true, message: `${verb === "approve" ? "Approved & published" : "Published"}. The answer was lost; the update shows it is published.` };
    }
    return { published: false, message: `The answer was lost and the update is not published. ${AGAIN}` };
  } catch {
    return { published: false, message: `The answer was lost and the update could not be checked, so whether it was published is not known. ${AGAIN}` };
  }
}

export function PublicationConfirm({ shown, verb, busy, onConfirm, onCancel, testid }) {
  return (
    <div className="mt-3 rounded-lg border border-equine-hairline p-3 text-[13px]" data-testid={testid}>
      <div className="label-eyebrow mb-1">{internalNote(shown) ? "Internal note" : noneNow(shown) ? "No one can read this now" : noReaders(shown) ? "No owner reads this yet" : "The owner will read"}</div>
      <p className="text-equine-ink whitespace-pre-line" data-testid={`${testid}-copy`}>{shown.body}</p>
      <p className="text-equine-inkMuted mt-1" data-testid={`${testid}-audience`}>{audienceLine(shown)}</p>
      <div className="flex gap-2 mt-2">
        <button type="button" onClick={onConfirm} disabled={busy} data-testid={`${testid}-confirm`}
          className="btn-primary !py-1.5 !px-3 text-[12.5px] disabled:opacity-40">
          {verb === "approve" ? "Approve and publish exactly this" : "Publish exactly this"}
        </button>
        <button type="button" onClick={onCancel} disabled={busy} data-testid={`${testid}-cancel`}
          className="text-[12.5px] text-equine-inkMuted disabled:opacity-40">Cancel</button>
      </div>
    </div>
  );
}
