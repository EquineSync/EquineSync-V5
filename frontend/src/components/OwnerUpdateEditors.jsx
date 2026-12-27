import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import useCommunicationDraft from "../hooks/useCommunicationDraft";
import { RecoveryStatus } from "../context/InputRecoveryContext";

const EMPTY = { kind: "routine", visibility: "owner_facing", body: "", sensitive: false };
// The copy a card opened was finished already (the journal found only its completion), with no other copy, held action
// or check in progress: nothing of it is left to confirm.
const finishedCopyReviewed = (draft) => Boolean(draft.recovery.ready && draft.recovery.completionReviewed
  && !draft.recovery.retainedCopies && !draft.pending && !draft.busy);
export function CommunicationDraftStatus({ draft }) {
  return <><RecoveryStatus recovery={draft.recovery} />{draft.error && <p role="alert" className="text-sm text-equine-clay mt-2">{draft.error}</p>}{draft.pending && <p role="status" className="text-sm mt-2">Checking the receipt will confirm the original action without sending it again.</p>}</>;
}
export function OwnerUpdateEditor({ horseId, update, onSuccess, openInitially = false, onOpenChange, seed }) {
  const [open, setOpen] = useState(openInitially);
  const initial = update ? { kind: update.kind, visibility: update.visibility, body: update.body, sensitive: Boolean(update.sensitive) } : EMPTY;
  const [form, setForm] = useState(initial);
  const action = update ? "edit" : "create";
  const draft = useCommunicationDraft({ adapter: `owner_update_${action}`, subjectId: horseId, recordId: update?.id, sourceVersion: update?.updated_at,
    form, setForm: value => { setForm(value); if (update) { setOpen(true); onOpenChange?.(true); } }, emptyForm: initial,
    lockForm: EMPTY,
    label: update ? "Owner update edits" : "New owner update",
    validate: () => !form.body.trim() ? "Add an update before saving." : null,
    command: (request_id, requestContext) => update ? api.patch(`/owner-updates/${update.id}`, { ...form, request_id, source_version: update.updated_at }, requestContext) : api.post("/owner-updates", { ...form, horse_id: horseId, request_id }, requestContext),
    receiptPath: id => `/owner-updates/command-receipts/${action}/${id}`,
    onSuccess: result => { setOpen(false); onOpenChange?.(false); onSuccess?.(result); },
    reviewCompletion: Boolean(update?.recoveryOnly),
  });
  // T3: text the trainer chose from an owner update draft joins the body; they still edit and save it.
  // Never while a save is held (its input must stay exactly as sent), never replacing what is already
  // written, and the kind changes only from the default.
  const held = useRef(false);
  held.current = Boolean(draft.pending || draft.busy);
  const [seedNotice, setSeedNotice] = useState("");
  useEffect(() => {
    if (update || !seed?.body) return;
    if (held.current) { setSeedNotice("Finish or check the update being saved before adding the draft."); return; }
    setSeedNotice("");
    setForm(f => ({ ...f, body: f.body.trim() ? `${f.body.trimEnd()}\n\n${seed.body}` : seed.body,
                    kind: f.kind === EMPTY.kind ? "training" : f.kind }));
  }, [update, seed]);
  useEffect(() => {
    if (!draft.pending && !draft.busy) setSeedNotice("");  // the held save finished: the notice no longer applies
  }, [draft.pending, draft.busy]);
  // An unfinished-confirmation card leaves once its copy is finished: here, or (FF-11-R005) earlier, when the journal finds
  // only the completed copy of an edit already saved and nothing else is held or typed.
  const cardDone = useRef(false);
  const finishedCopy = finishedCopyReviewed(draft) && JSON.stringify(form) === JSON.stringify(initial);
  useEffect(() => {
    if (!update?.recoveryOnly || cardDone.current || (draft.recovery.status !== "completed" && !finishedCopy)) return;
    cardDone.current = true; onSuccess?.();
  }, [update?.recoveryOnly, draft.recovery.status, finishedCopy, onSuccess]);
  const id = suffix => update ? `edit-${suffix}-${update.id}` : `composer-${suffix}`;
  const toggle = next => { setOpen(next); onOpenChange?.(next); };
  if (update && !open) return <button data-testid={`update-edit-${update.id}`} onClick={() => toggle(true)} className="btn-secondary !py-1.5 !px-3">Edit</button>;
  return <form onSubmit={e => { e.preventDefault(); if (draft.pending || form.body.trim()) draft.submit(); }} className="space-y-3" data-testid={update ? `owner-update-editor-${update.id}` : "owner-update-create"}>
    <CommunicationDraftStatus draft={draft} />
    {seedNotice && <p role="status" className="text-sm">{seedNotice}</p>}
    <fieldset disabled={draft.busy || draft.pending} className="space-y-3">
      <div className="flex gap-3 flex-wrap">
        <select aria-label="Update kind" data-testid={id("kind")} value={form.kind} onChange={e => setForm({ ...form, kind: e.target.value })}>{["routine", "training", "wellness", "incident", "billing", "recap"].map(v => <option key={v}>{v}</option>)}</select>
        <select aria-label="Update visibility" data-testid={id("visibility")} value={form.visibility} onChange={e => setForm({ ...form, visibility: e.target.value })}>{["owner_facing", "internal"].map(v => <option key={v} value={v}>{v.replace("_", " ")}</option>)}</select>
      </div>
      <textarea aria-label="Owner update" data-testid={id("body")} value={form.body} onChange={e => setForm({ ...form, body: e.target.value })} rows={4} className="w-full border rounded-lg p-3" placeholder="Write a calm, clear update the owner will appreciate…" />
      <label className="flex gap-2 items-center"><input type="checkbox" data-testid={id("sensitive")} checked={form.sensitive} onChange={e => setForm({ ...form, sensitive: e.target.checked })} />Mark as sensitive</label>
      {form.sensitive && <p data-testid="composer-sensitive-hint" className="text-sm">Sensitive updates go to a manager for review before owners see them.</p>}
    </fieldset>
    <div className="flex justify-end gap-2">{update && <button type="button" onClick={() => draft.recovery.guardLeave(() => toggle(false))} className="btn-secondary">Close</button>}
      <button type="submit" disabled={draft.busy || (!draft.pending && !form.body.trim())} className="btn-primary" data-testid={update ? `edit-save-${update.id}` : "composer-submit"}>{draft.busy ? "Working…" : draft.pending ? "Check Update" : update ? "Save" : "Save Draft"}</button>
    </div>
  </form>;
}

export function ReviewNoteEditor({ update, open, onOpen, onClose, onSuccess }) {
  const [form, setForm] = useState({ review_note: "" });
  const draft = useCommunicationDraft({ adapter: "owner_update_review", subjectId: update.horse_id, recordId: update.id, sourceVersion: update.updated_at,
    form, setForm: value => { setForm(value); onOpen(); }, emptyForm: { review_note: "" }, label: "Review note",
    command: (request_id, requestContext) => api.post(`/owner-updates/${update.id}/request-changes`, { ...form, request_id, source_version: update.updated_at }, requestContext),
    receiptPath: id => `/owner-updates/command-receipts/review/${id}`, onSuccess: () => { onClose(); onSuccess(); },
    reviewCompletion: Boolean(update.recoveryOnly),
  });
  // FF-11-R005: a send-back already recorded leaves only its completed copy, which the account still lists. The card
  // for it leaves once the journal confirms that copy is finished and nothing else is held or typed, as it does when
  // the send-back is confirmed here.
  const cardDone = useRef(false);
  const finishedCopy = finishedCopyReviewed(draft) && !form.review_note;
  useEffect(() => {
    if (!update.recoveryOnly || cardDone.current || (draft.recovery.status !== "completed" && !finishedCopy)) return;
    cardDone.current = true; onClose(); onSuccess();
  }, [update.recoveryOnly, draft.recovery.status, finishedCopy, onClose, onSuccess]);
  if (!open) return <button data-testid={`review-request-changes-${update.id}`} onClick={onOpen} className="btn-secondary !py-1.5 !px-3">Request Changes</button>;
  return <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 px-4" data-testid="review-note-modal"><div className="w-full max-w-md bg-equine-surface rounded-2xl p-6">
    <h3 className="font-display text-xl">Request Changes</h3><p className="text-sm mb-3">Add an optional note for the author. The update returns to draft.</p>
    <CommunicationDraftStatus draft={draft} />
    <textarea aria-label="Review note" data-testid="review-note-input" maxLength={500} disabled={draft.busy || draft.pending} value={form.review_note} onChange={e => setForm({ review_note: e.target.value })} rows={4} className="w-full border rounded-lg p-3" />
    <div className="flex gap-2 justify-end mt-4"><button onClick={() => draft.recovery.guardLeave(onClose)} className="btn-secondary">Close</button><button data-testid="review-note-submit" onClick={draft.submit} disabled={draft.busy} className="btn-primary">{draft.pending ? "Check Review" : "Send Back"}</button></div>
  </div></div>;
}
