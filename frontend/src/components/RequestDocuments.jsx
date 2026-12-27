import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";

// FF-11-R002: the documents a care request names (attachment_document_ids). The server refuses a whole request when one
// of them breaks its rule (backend/core/care_owner_requests.py _clean), so only those that meet it are offered: this
// horse's, filed in this barn, uploaded by the person asking, with the upload finished and not removed or declined.
export const MAX_REQUEST_DOCUMENTS = 5;   // MAX_ATTACHMENTS there
export const DOCUMENT_REFUSED = "care_request_bad_attachment";
const mayAttach = (doc, { horseId, barnId, userId }) => doc?.horse_id === horseId && doc.barn_id === barnId
  && doc.uploaded_by_user_id === userId && doc.status === "uploaded" && !doc.archived_at;

// `chosen` never holds a document that isn't in `items`, so nothing is sent that the person can't see. `load` answers
// with what can be attached now, or null when the read failed and both stay as they were.
export function useRequestDocuments(horseId, { user, barnId, capture, requestConfig }) {
  const [read, setRead] = useState({ state: "loading", items: [] });
  const [chosen, setChosen] = useState([]);
  const latest = useRef(0);
  const userId = user?.id;
  const load = useCallback(async () => {
    const captured = capture(), turn = ++latest.current;
    const current = () => captured() && turn === latest.current;   // an older read never replaces a newer one's answer
    let items = [], mayAdd = false;
    setRead((was) => ({ ...was, state: "loading" }));
    try {
      const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/documents`, requestConfig);
      items = data.items.filter((doc) => mayAttach(doc, { horseId, barnId, userId }));   // an answer that is no list fails here
      mayAdd = data.can_upload;
    } catch (error) {
      if (![403, 404].includes(error?.response?.status)) {
        if (current()) setRead((was) => ({ ...was, state: "failed" }));
        return null;
      }
    }
    if (current()) {
      // Someone with none to attach who can't list or add documents here is shown nothing about them, unless some were
      // showing before.
      setRead((was) => ({ state: items.length || mayAdd || was.items.length ? "ready" : "off", items }));
      setChosen((now) => now.filter((id) => items.some((doc) => doc.id === id)));
    }
    return items;
  }, [horseId, barnId, userId, capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  const toggle = (id) => setChosen((now) => (now.includes(id) ? now.filter((one) => one !== id) : [...now, id]));
  return { ...read, chosen, toggle, load };
}

// Two papers of one kind often share a title, so each also says its kind and a date, and its file name where another
// still reads the same.
const words = (doc) => {
  const name = doc.title || doc.kind_label;
  const date = doc.issued_at ? `issued ${fmtDate(doc.issued_at)}` : doc.uploaded_at && `added ${fmtDate(doc.uploaded_at)}`;
  return [name, doc.kind_label !== name && doc.kind_label, date].filter(Boolean).join(", ");
};
const labels = (items) => items.map(words).map((one, index, all) => (
  items[index].filename && all.indexOf(one) !== all.lastIndexOf(one) ? `${one}, ${items[index].filename}` : one));

export default function RequestDocuments({ documents: { state, items, chosen, toggle, load } }) {
  const hintId = useId();
  if (state === "off") return null;
  const full = chosen.length >= MAX_REQUEST_DOCUMENTS, names = labels(items);
  return <fieldset className="space-y-1" aria-describedby={items.length ? hintId : undefined} data-testid="owner-change-request-documents">
    <legend className="text-sm font-medium">Documents to attach (optional)</legend>
    {items.length > 0 && <p id={hintId} className="text-sm text-equine-inkMuted">Choose up to {MAX_REQUEST_DOCUMENTS} that you uploaded. Attaching a document gives no one new access to it.</p>}
    {items.map((doc, index) => <label key={doc.id} className="flex items-center gap-2 min-h-11 text-sm">
      <input type="checkbox" className="shrink-0" checked={chosen.includes(doc.id)} disabled={full && !chosen.includes(doc.id)} onChange={() => toggle(doc.id)} />
      <span className="min-w-0 break-words">{names[index]}</span>
    </label>)}
    {full && <p role="status" className="text-sm">You have chosen {MAX_REQUEST_DOCUMENTS}, the most one request can take.</p>}
    {state === "loading" && <p role="status" className="text-sm">Loading your documents…</p>}
    {state === "failed" && <p role="alert" className="text-sm">{items.length
      ? "Your documents could not be refreshed. What shows here is from the last read."
      : "Your documents could not be loaded. You can send this request without them."}</p>}
    {state === "ready" && !items.length && <p className="text-sm text-equine-inkMuted">You have no documents to attach now. Ones you upload for this horse at this barn can be attached, unless the barn declines them.</p>}
    <button type="button" className="btn-secondary min-h-11" onClick={load}>Refresh Documents</button>
  </fieldset>;
}
