import React, { useCallback, useEffect, useId, useState } from "react";
import { api, fmtDate } from "../lib/api";

// FF-11-R002: the documents a care request names (attachment_document_ids). The server refuses a whole request when one
// of them breaks its rule (backend/core/care_owner_requests.py _clean), so only those that meet it are offered: this
// horse's, filed in this barn, uploaded by the person asking, with the upload finished and not removed or declined.
export const MAX_REQUEST_DOCUMENTS = 5;   // MAX_ATTACHMENTS there
export const DOCUMENT_REFUSED = "care_request_bad_attachment";
const mayAttach = (doc, { horseId, barnId, userId }) => doc?.horse_id === horseId && doc.barn_id === barnId
  && doc.uploaded_by_user_id === userId && doc.status === "uploaded" && !doc.archived_at;

// `chosen` never holds a document that isn't in `items`: each read takes off those it no longer returns, and a failed
// one takes off all of them, so nothing is sent that the person can't see. `load` answers with what can be attached
// now, or null when that isn't known.
export function useRequestDocuments(horseId, { user, barnId, capture, requestConfig }) {
  const [read, setRead] = useState({ state: "loading", items: [] });
  const [chosen, setChosen] = useState([]);
  const userId = user?.id;
  const load = useCallback(async () => {
    const current = capture();
    const show = (state, items = []) => {
      if (!current()) return;
      setRead({ state, items });
      setChosen((now) => now.filter((id) => items.some((doc) => doc.id === id)));
    };
    setRead((now) => ({ ...now, state: "loading" }));
    try {
      const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/documents`, requestConfig);
      const items = data.items.filter((doc) => mayAttach(doc, { horseId, barnId, userId }));   // an answer that is no list fails here
      show("ready", items);
      return items;
    } catch (error) {
      // A reader the documents list refuses (most lessees) has none to attach, and nothing about documents shows.
      show([403, 404].includes(error?.response?.status) ? "off" : "failed");
      return null;
    }
  }, [horseId, barnId, userId, capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  const toggle = (id) => setChosen((now) => (now.includes(id) ? now.filter((one) => one !== id) : [...now, id]));
  return { ...read, chosen, toggle, load };
}

// Two papers of one kind often share a title, so each also says its kind and a date.
const words = (doc) => {
  const name = doc.title || doc.kind_label;
  const date = doc.issued_at ? `issued ${fmtDate(doc.issued_at)}` : doc.uploaded_at && `added ${fmtDate(doc.uploaded_at)}`;
  return [name, doc.kind_label !== name && doc.kind_label, date].filter(Boolean).join(", ");
};

export default function RequestDocuments({ documents: { state, items, chosen, toggle, load } }) {
  const hintId = useId();
  if (state === "off") return null;
  const full = chosen.length >= MAX_REQUEST_DOCUMENTS;
  return <fieldset className="space-y-1" aria-describedby={items.length ? hintId : undefined} data-testid="owner-change-request-documents">
    <legend className="text-sm font-medium">Documents to attach (optional)</legend>
    {state === "loading" && <p role="status" className="text-sm">Loading your documents…</p>}
    {state === "failed" && <>
      <p role="alert" className="text-sm">Your documents could not be loaded. You can send this request without them.</p>
      <button type="button" className="btn-secondary min-h-11" onClick={load}>Try again</button>
    </>}
    {state === "ready" && !items.length && <p className="text-sm text-equine-inkMuted">There is nothing to attach yet. You can attach documents you uploaded for this horse.</p>}
    {items.length > 0 && <p id={hintId} className="text-sm text-equine-inkMuted">Choose up to {MAX_REQUEST_DOCUMENTS} that you uploaded. Attaching a document gives no one new access to it.</p>}
    {items.map((doc) => <label key={doc.id} className="flex items-center gap-2 min-h-11 text-sm">
      <input type="checkbox" className="shrink-0" checked={chosen.includes(doc.id)} disabled={full && !chosen.includes(doc.id)} onChange={() => toggle(doc.id)} />
      <span className="min-w-0 break-words">{words(doc)}</span>
    </label>)}
    {full && <p role="status" className="text-sm">You have chosen {MAX_REQUEST_DOCUMENTS}, the most one request can take.</p>}
  </fieldset>;
}
