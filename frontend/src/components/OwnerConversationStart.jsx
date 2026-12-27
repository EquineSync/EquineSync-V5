import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import useCommunicationDraft from "../hooks/useCommunicationDraft";
import { conversationHref } from "../lib/participantInbox";
import MessageCareRecipients from "./MessageCareRecipients";
import { CommunicationDraftStatus } from "./OwnerUpdateEditors";
import { ShareFromLink, SharedListingDraft } from "../features/directory/SharedListing";

// Founder, 4 Nov 2026: an adult owner may start a conversation about their own horse. The server answers 404 while
// COMMS_FEATURES=owner_conversations is off and refuses anyone else, a minor included; then nothing shows. A saved draft
// stays in Private drafts if the way in goes (the switch, or their last horse). A check that merely failed can be retried.
const ROOT = "/messages/owner-conversations";
const EMPTY_FORM = { subject: "", body: "" };
const FIELD = "block w-full rounded-lg border p-3 mt-1 text-[color:var(--es-text)] bg-equine-surface";

export default function OwnerConversationStart({ request, onStarted }) {
  const [may, setMay] = useState(false);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let live = true;
    setMay(false); setFailed(false);
    (async () => {
      try {
        const { data } = await api.get(`${ROOT}/horses`, request);
        if (live) setMay(Boolean(data?.horses?.length));
      } catch (e) {    // this box never gets in the way of reading Messages
        if (live) setFailed(![403, 404].includes(e?.response?.status));
      }
    })();
    return () => { live = false; };
  }, [request, retry]);
  if (failed) return <p className="mb-5 text-sm" data-testid="owner-conversation-unchecked">We couldn't check whether you can start a conversation.{" "}
    <button type="button" className="underline min-h-11" onClick={() => setRetry(value => value + 1)}>Try again</button></p>;
  return may ? <Compose onStarted={onStarted} /> : null;
}

function Compose({ onStarted }) {
  const [form, setForm] = useState(EMPTY_FORM);
  const [ready, setReady] = useState(false);
  const [open, setOpen] = useState(false);
  const [recipientRefresh, setRecipientRefresh] = useState(0);
  const [sent, setSent] = useState(null);
  // FF-27 D5: a directory listing a Share link attached (?share=). Sent only while attached, so an older server, which
  // refuses fields it doesn't know here, is never sent it; it opens the box.
  const [shared, setShared] = useState(null);
  const [clearShare, setClearShare] = useState(0);
  const attach = useCallback(found => { setShared(found); setOpen(true); }, []);
  const draft = useCommunicationDraft({ adapter: "message_composer", form, setForm, emptyForm: EMPTY_FORM, label: "New conversation",
    validate: () => !form.subject.trim() || !form.body.trim() ? "Add a subject and message before sending."
      : !ready ? "Choose a horse and who this goes to." : null,
    command: (request_id, requestContext) => api.post(ROOT, { request_id, horse_id: form.horse_id, selected_recipient_ids: form.selected_recipient_ids,
      recipient_context_version: form.recipient_context_version, subject: form.subject, body: form.body,
      ...(shared ? { shared_listing_id: shared.listing_id } : {}) }, requestContext),
    receiptPath: id => `/messages/send-receipts/${id}`,
    onError: err => { if ([403, 404, 409].includes(err?.response?.status)) setRecipientRefresh(value => value + 1); },
    onSuccess: data => { setSent(data.id); setOpen(false); setShared(null); setClearShare(n => n + 1); onStarted?.(); },
  });
  // A restored draft or an unconfirmed send is never left behind a closed box.
  const showing = open || draft.pending || draft.busy || Boolean(form.subject || form.body || form.horse_id);
  const held = draft.busy || draft.pending;
  const send = e => { e.preventDefault(); if (!draft.busy) draft.submit(); };
  return <div className="mb-5 space-y-3" data-testid="owner-conversation-start">
    <ShareFromLink onShare={attach} clear={clearShare} />
    <CommunicationDraftStatus draft={draft} />
    {sent && !showing && <p role="status">Sent. <Link to={conversationHref(sent)} className="underline">Open the conversation</Link></p>}
    {!showing && <button type="button" className="btn-secondary min-h-11" onClick={() => { setSent(null); setOpen(true); }}>Start a conversation</button>}
    {showing && <form onSubmit={send} className="space-y-3" data-testid="owner-conversation-form">
      <h3 className="font-display text-xl">New Conversation</h3>
      <fieldset disabled={held} className="space-y-3">
        <MessageCareRecipients root={ROOT} horseRequired form={form} onChange={change => setForm(current => ({ ...current, ...change }))}
          requestContext={draft.requestContext} disabled={held} onReady={setReady} enabled={draft.recovery.ready} refreshKey={recipientRefresh} />
        <label className="block text-sm">Subject
          <input value={form.subject} maxLength={160} className={FIELD} onChange={e => setForm(current => ({ ...current, subject: e.target.value }))} />
        </label>
        <label className="block text-sm">Message
          <textarea value={form.body} maxLength={4000} rows={5} className={FIELD} onChange={e => setForm(current => ({ ...current, body: e.target.value }))} />
        </label>
        {shared && <SharedListingDraft shared={shared} disabled={held} testid="owner-conversation-shared-listing"
          onRemove={() => { setShared(null); setClearShare(n => n + 1); }} />}
      </fieldset>
      <p className="text-sm">Your words are kept privately until you send them. Barn management can read messages in this barn.</p>
      <div className="flex flex-wrap gap-2">
        <button className="btn-primary min-h-11 disabled:opacity-50" disabled={draft.busy}>{draft.pending ? "Check the sent message" : draft.busy ? "Sending…" : "Send"}</button>
        {!held && !form.subject && !form.body && !form.horse_id && !shared && <button type="button" className="btn-secondary min-h-11" onClick={() => setOpen(false)}>Close</button>}
      </div>
    </form>}
  </div>;
}
