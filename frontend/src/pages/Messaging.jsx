import React, { useEffect, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { sha256Hex, putToIntent } from "../lib/uploads";
import { useAuth } from "../context/AuthContext";
import { Card, PageHeader, StatusPill } from "../components/Primitives";

export default function Messaging() {
  const [messages, setMessages] = useState([]);
  const [form, setForm] = useState({ subject: "", body: "", visibility: "staff_only" });
  // FD-2026-09-20-27: a minor-safety refusal explains itself to the sender.
  const [blocked, setBlocked] = useState(null);
  // G1 WS-E communications: attachments (-010) and read acknowledgment (-009)
  const { user } = useAuth();
  const [files, setFiles] = useState([]);
  const [sending, setSending] = useState(false);

  const load = () => api.get("/messages").then((r) => setMessages(r.data));
  useEffect(() => { load(); }, []);

  const send = async (e) => {
    e.preventDefault();
    setBlocked(null);
    setSending(true);
    try {
      const attachment_ids = [];
      for (const file of files) {
        const intent = await api.post("/messages/attachments/upload-intent", { filename: file.name, mime_type: file.type || "application/pdf", byte_size: file.size });
        await putToIntent(intent.data.upload, file);
        const sha256 = await sha256Hex(file);
        await api.post(`/messages/attachments/${intent.data.attachment.id}/confirm`, { byte_size: file.size, sha256: sha256 || undefined });
        attachment_ids.push(intent.data.attachment.id);
      }
      await api.post("/messages", attachment_ids.length ? { ...form, attachment_ids } : form);
      setForm({ subject: "", body: "", visibility: "staff_only" }); setFiles([]);
      load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (detail && typeof detail === "object" && detail.notice) {
        setBlocked(detail.notice);
        return;
      }
      toast.error(typeof detail === "string" ? detail : detail?.message || "The message could not be sent.");
    } finally { setSending(false); }
  };

  const acknowledge = async (m) => {
    try { await api.post(`/messages/${m.id}/read`); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not acknowledge."); }
  };
  const openAttachment = async (m, a) => {
    try { const r = await api.get(`/messages/${m.id}/attachments/${a.id}/download`); window.open(r.data.url, "_blank", "noopener"); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not open the attachment."); }
  };
  const mine = (m) => m.from_user_id === user?.id;
  const ackedByMe = (m) => (m.read_by || []).some((r) => r.user_id === user?.id);

  return (
    <div data-testid="messaging-page">
      <PageHeader eyebrow="Communication" title="Messaging" subtitle="Internal messages and announcements with role-based visibility." />

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <Card className="lg:col-span-1">
          <h2 className="font-display text-2xl mb-4">New message</h2>
          <form onSubmit={send} className="space-y-3" data-testid="message-form">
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
            <button className="btn-primary w-full disabled:opacity-50" disabled={sending} data-testid="message-send">{sending ? "Sending…" : "Send"}</button>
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
