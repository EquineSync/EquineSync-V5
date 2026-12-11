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

export function audienceLine(shown) {
  if (internalNote(shown)) return "An internal note: no owner reads it.";
  return shown?.audience?.length ? `Read by: ${shown.audience.map((person) => person.name).join(", ")}`
    : "No one reads this horse's updates yet.";
}

export function publishedNotice(shown, verb) {
  if (internalNote(shown)) return `${verb === "approve" ? "Approved" : "Published"} as an internal note. No owner reads it.`;
  if (noReaders(shown)) {
    return `${verb === "approve" ? "Approved & published" : "Published"}. No one reads this horse's updates yet, so no one was told.`;
  }
  return verb === "approve" ? "Approved & published to the owner." : "Published to the owner.";
}

export function PublicationConfirm({ shown, verb, busy, onConfirm, onCancel, testid }) {
  return (
    <div className="mt-3 rounded-lg border border-equine-hairline p-3 text-[13px]" data-testid={testid}>
      <div className="label-eyebrow mb-1">{internalNote(shown) ? "Internal note" : noReaders(shown) ? "No owner reads this yet" : "The owner will read"}</div>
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
