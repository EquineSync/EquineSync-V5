import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";

// FF-11-R002: the documents a care request names (attachment_document_ids). The server refuses a whole request when one
// of them breaks its rule (backend/core/care_owner_requests.py _clean), so only those that meet it are offered: this
// horse's, filed in this barn, uploaded by the person asking, with the upload finished and not removed, declined or
// revoked.
export const MAX_REQUEST_DOCUMENTS = 5;   // MAX_ATTACHMENTS there
export const DOCUMENT_REFUSED = "care_request_bad_attachment";
const mayAttach = (doc, { horseId, barnId, userId }) => doc?.horse_id === horseId && doc.barn_id === barnId
  && doc.uploaded_by_user_id === userId && doc.status === "uploaded" && !doc.archived_at;

// `items` and `chosen` change together, so nothing is chosen that the person can't see. `takenOff`: a read took off
// something chosen, said until they choose again. `shown`: a read has ended with something to say (a failure too), so
// the picker stays from then on.
export function useRequestDocuments(horseId, { user, barnId, capture, requestConfig }) {
  const [picker, setPicker] = useState({ state: "loading", items: [], chosen: [], mayAdd: false, takenOff: false, shown: false });
  const latest = useRef(0);
  const userId = user?.id;
  const load = useCallback(async () => {
    const captured = capture(), turn = ++latest.current;
    const settle = (change) => { if (captured() && turn === latest.current) setPicker(change); };   // an older read never replaces a newer one's answer
    let items = [], mayAdd = false;
    setPicker((was) => ({ ...was, state: "loading" }));
    try {
      const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/documents`, requestConfig);
      items = data.items.filter((doc) => mayAttach(doc, { horseId, barnId, userId }));   // an answer that is no list fails here
      mayAdd = Boolean(data.can_upload);
    } catch (error) {
      if (![403, 404].includes(error?.response?.status)) { settle((was) => ({ ...was, state: "failed", shown: true })); return; }
    }
    settle((was) => {
      const chosen = was.chosen.filter((id) => items.some((doc) => doc.id === id));
      // Someone with none to attach who can't list or add documents here is shown nothing about them.
      const shown = was.shown || mayAdd || items.length > 0;
      return { state: shown ? "ready" : "off", items, chosen, mayAdd, takenOff: was.takenOff || chosen.length < was.chosen.length, shown };
    });
  }, [horseId, barnId, userId, capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  const toggle = (id) => setPicker((was) => ({ ...was, takenOff: false, chosen: was.chosen.includes(id) ? was.chosen.filter((one) => one !== id) : [...was.chosen, id] }));
  return { ...picker, toggle, load };
}

// The picker as a request was sent with it: shown until the barn's answer is known, whatever a later read says.
export const asSent = (documents) => ({ ...documents, state: documents.shown ? "sent" : "off" });

// Two papers of one kind often share a title, so each also says its kind and a date. Those that still read the same get
// their file names, and those that match even then are numbered.
const words = (doc) => {
  const name = doc.title || doc.kind_label;
  const date = doc.issued_at ? `issued ${fmtDate(doc.issued_at)}` : doc.uploaded_at && `added ${fmtDate(doc.uploaded_at)}`;
  return [name, doc.kind_label !== name && doc.kind_label, date].filter(Boolean).join(", ");
};
const tellApart = (all, more) => all.map((one, index) => {
  const same = all.flatMap((other, at) => (other === one ? [at] : []));
  return same.length > 1 ? more(one, index, same) : one;
});
const labels = (items) => tellApart(
  tellApart(items.map(words), (one, index) => [one, items[index].filename].filter(Boolean).join(", ")),
  (one, index, same) => `${one} (${same.indexOf(index) + 1} of ${same.length})`,
);

export default function RequestDocuments({ documents: { state, items, chosen, mayAdd, takenOff, toggle, load } }) {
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
    {takenOff && <p role="alert" className="text-sm">One or more documents you chose can't be attached any more, so they were taken off.</p>}
    {state === "loading" && <p role="status" className="text-sm">Loading your documents…</p>}
    {state === "failed" && <p role="alert" className="text-sm">{items.length
      ? "Your documents could not be refreshed. What shows here is from the last read."
      : "Your documents could not be loaded. You can send this request without them."}</p>}
    {state === "ready" && !items.length && <p className="text-sm text-equine-inkMuted">You have no documents to attach now.{mayAdd && " Ones you upload for this horse at this barn can be attached, unless the barn declines or revokes them."}</p>}
    <button type="button" className="btn-secondary min-h-11" onClick={load}>Refresh Documents</button>
  </fieldset>;
}
