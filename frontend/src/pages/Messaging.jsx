import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate, activeBarn } from "../lib/api";
import { sha256Hex, putToIntent } from "../lib/uploads";
import { useAuth } from "../context/AuthContext";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import useCommunicationDraft from "../hooks/useCommunicationDraft";
import { CommunicationDraftStatus } from "../components/OwnerUpdateEditors";
const EMPTY_FORM = { subject: "", body: "", visibility: "staff_only" };

export default function Messaging() {
  const { user } = useAuth();
  return <MessagingWorkspace key={JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id, user?.role])} user={user} />;
}
function MessagingWorkspace({ user }) {
  const [messages, setMessages] = useState([]);
  const [form, setForm] = useState(EMPTY_FORM);
  // FD-2026-09-20-27: a minor-safety refusal explains itself to the sender.
  const [blocked, setBlocked] = useState(null);
  // G1 WS-E communications: attachments (-010) and read acknowledgment (-009)
  const [files, setFiles] = useState([]);
  const [uploading, setUploading] = useState(false);
  const uploaded = useRef([]);
  const generation = useRef(0);
  useEffect(() => () => { generation.current += 1; }, []);
  const draft = useCommunicationDraft({ adapter: "message_composer", form, setForm, emptyForm: EMPTY_FORM, label: "Message",
    validate: () => !form.subject.trim() || !form.body.trim() ? "Add a subject and message before sending." : null,
    onLeaveSubmit: () => send(),
    command: (request_id, requestContext) => api.post("/messages", { ...form, request_id, ...(uploaded.current.length ? { attachment_ids: uploaded.current } : {}) }, requestContext),
    receiptPath: id => `/messages/send-receipts/${id}`,
    onLock: () => { generation.current += 1; setFiles([]); uploaded.current = []; setUploading(false); setBlocked(null); setMessages([]); },
    onError: err => { const detail = err?.response?.data?.detail; if (detail?.notice) setBlocked(detail.notice); else toast.error(typeof detail === "string" ? detail : detail?.message || "The message could not be sent."); },
    onSuccess: () => { setFiles([]); uploaded.current = []; load(); },
  });
  const sending = uploading || draft.busy;

  const requestContext = draft.requestContext;
  const load = useCallback(() => {
    const version = generation.current;
    return api.get("/messages", requestContext).then(r => { if (version === generation.current) setMessages(Array.isArray(r.data) ? r.data : []); });
  }, [requestContext]);
  useEffect(() => { load(); }, [load]);

  const send = async (e) => {
    e?.preventDefault();
    if (sending) return;
    if (draft.pending) return draft.check();
    if (!form.subject.trim() || !form.body.trim()) { toast.error("Add a subject and message before sending."); return false; }
    setBlocked(null); setUploading(true);
    const version = generation.current;
    const current = () => version === generation.current;
    try {
      // Preserve text before upload preparation. File bytes retain their
      // existing online-only lifecycle and are not advertised as recovered.
      await draft.recovery.preserve({ form, pendingCreate: null });
      if (!current()) return;
      const attachment_ids = [];
      for (const file of files) {
        const intent = await api.post("/messages/attachments/upload-intent", { filename: file.name, mime_type: file.type || "application/pdf", byte_size: file.size }, draft.requestContext);
        if (!current()) return;
        await putToIntent(intent.data.upload, file);
        if (!current()) return;
        const sha256 = await sha256Hex(file);
        if (!current()) return;
        await api.post(`/messages/attachments/${intent.data.attachment.id}/confirm`, { byte_size: file.size, sha256: sha256 || undefined }, draft.requestContext);
        if (!current()) return;
        attachment_ids.push(intent.data.attachment.id);
      }
      uploaded.current = attachment_ids;
      return await draft.submit();
    } catch (err) {
      if (current()) toast.error("Attachment preparation did not finish. Your message text remains private; review and reselect files before sending.");
    } finally { if (current()) setUploading(false); }
  };

  const acknowledge = async (m) => {
    const version = generation.current;
    try { await api.post(`/messages/${m.id}/read`, undefined, draft.requestContext); if (version === generation.current) load(); }
    catch (err) { if (version === generation.current) toast.error(err?.response?.data?.detail || "Could not acknowledge."); }
  };
  const openAttachment = async (m, a) => {
    const version = generation.current;
    try { const r = await api.get(`/messages/${m.id}/attachments/${a.id}/download`, draft.requestContext); if (version === generation.current) window.open(r.data.url, "_blank", "noopener"); }
    catch (err) { if (version === generation.current) toast.error(err?.response?.data?.detail || "Could not open the attachment."); }
  };
  const mine = (m) => m.from_user_id === user?.id;
  const ackedByMe = (m) => (m.read_by || []).some((r) => r.user_id === user?.id);

  return (
    <div data-testid="messaging-page">
      <PageHeader eyebrow="Communication" title="Messaging" subtitle="Internal messages and announcements with role-based visibility." />

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <Card className="lg:col-span-1">
          <h2 className="font-display text-2xl mb-4">New message</h2>
          <CommunicationDraftStatus draft={draft} />
          <form onSubmit={send} className="space-y-3" data-testid="message-form">
            <fieldset disabled={sending || draft.pending} className="space-y-3">
            <input required value={form.subject} onChange={(e) => setForm({ ...form, subject: e.target.value })} placeholder="Subject" className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none" />
            <textarea required value={form.body} onChange={(e) => setForm({ ...form, body: e.target.value })} placeholder="Message…" rows={5} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none" />
            <select value={form.visibility} onChange={(e) => setForm({ ...form, visibility: e.target.value })} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none">
              <option value="staff_only">Staff Only</option>
              <option value="owner_visible">Owner Visible</option>
              <option value="parent_visible">Parent Visible</option>
              <option value="admin_only">Admin Only</option>
            </select>
            <label className="block text-[11px] text-equine-platinum/60">Attachments (PDF, JPEG, PNG)
              <input type="file" multiple accept="application/pdf,image/jpeg,image/png" onChange={(e) => setFiles(Array.from(e.target.files || []))} className="block text-[12px] mt-1" data-testid="message-attachments" />
            </label>
            {files.length > 0 && <div className="text-[12px] text-equine-platinum/60" data-testid="message-attachment-names">{files.map((f) => f.name).join(", ")}</div>}
            </fieldset>
            <p className="text-[12px]">Message text is privately recoverable. Selected attachment files must be reselected after reopening; interrupted uploads are not automatically sent.</p>
            <button className="btn-primary w-full disabled:opacity-50" disabled={sending} data-testid="message-send">{sending ? "Sending…" : draft.pending ? "Check message" : "Send"}</button>
          </form>
          {blocked && (
            <div role="alert" data-testid="message-blocked-notice" className="mt-4 rounded-lg border border-amber-400/50 bg-amber-400/10 p-3 text-[13px] space-y-1.5">
              <div className="font-medium text-equine-ivory">{blocked.title}</div>
              <div className="text-equine-silver/80">{blocked.why}</div>
              <div className="text-equine-ivory">{blocked.how_to_resolve}</div>
              {Array.isArray(blocked.students) && blocked.students.length > 0 && (
                <ul className="list-disc pl-5 text-equine-silver/90" data-testid="message-blocked-students">
                  {blocked.students.map((st) => <li key={st.id}>{st.display_name}</li>)}
                </ul>
              )}
              <div className="text-[12px] text-equine-silver/60">This notice is also in your inbox.</div>
              <button type="button" className="text-[12px] underline" onClick={() => setBlocked(null)} data-testid="message-blocked-dismiss">Dismiss</button>
            </div>
          )}
        </Card>

        <Card className="lg:col-span-2">
          <h2 className="font-display text-2xl mb-4">Inbox</h2>
          {messages.map((m) => (
            <div key={m.id} className="py-4 hairline">
              <div className="flex items-center justify-between mb-1">
                <div className="text-equine-ivory">{m.subject}</div>
                <StatusPill tone="neutral">{m.visibility.replace('_', ' ')}</StatusPill>
              </div>
              <div className="text-[12.5px] text-equine-platinum/60">From {m.from_name} · {fmtDate(m.created_at)}</div>
              <div className="text-equine-silver/80 text-[14px] mt-2">{m.body}</div>
              {(m.attachments || []).length > 0 && (
                <div className="mt-2 flex flex-wrap gap-2" data-testid={`message-attachments-${m.id}`}>
                  {m.attachments.map((a) => <button key={a.id} type="button" onClick={() => openAttachment(m, a)} data-testid={`message-attachment-${a.id}`} className="text-[12px] px-2 py-1 rounded border border-equine-silver/15 text-equine-lilac">{a.filename}</button>)}
                </div>
              )}
              <div className="mt-2 flex items-center justify-between gap-3 flex-wrap">
                <div className="text-[12px] text-equine-platinum/50" data-testid={`message-read-by-${m.id}`}>
                  {(m.read_by || []).length > 0 ? `Read by ${m.read_by.map((r) => r.name).join(", ")}` : mine(m) ? "Not yet acknowledged" : ""}
                </div>
                {!mine(m) && !ackedByMe(m) && <button type="button" onClick={() => acknowledge(m)} data-testid={`message-ack-${m.id}`} className="btn-secondary text-[12px] !py-1.5 !px-3">Acknowledge</button>}
                {!mine(m) && ackedByMe(m) && <span className="text-[12px] text-equine-sage" data-testid={`message-acked-${m.id}`}>Acknowledged</span>}
              </div>
            </div>
          ))}
        </Card>
      </div>
    </div>
  );
}
