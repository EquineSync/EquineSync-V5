// G1 A9 (D-V11, FD-2026-09-20-12): the horse's own documents — Coggins/EIA
// results, CVIs and vaccination certificates. The owner's documents, added by
// the owner or a granted provider, read by the owner, the facility's staff and
// the granted provider, removed by the owner only, never Premium-gated. The
// API says what the viewer may do; this component only renders it.
import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { FileText, Download, Link as LinkIcon, Trash2 } from "lucide-react";
import { api, fmtDate } from "../lib/api";
import { sha256Hex, putToIntent } from "../lib/uploads";

const ACCEPT = "application/pdf,image/jpeg,image/png";

export default function HorseDocumentsSection({ horseId, testid = "horse-documents", title = "Horse documents" }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ kind: "coggins_eia", title: "", issued_at: "", expires_at: "", issuer: "" });
  const [file, setFile] = useState(null);
  // G1 WS-E documents: requests, decline, revoke, correction (ES-FEAT-DOCUMENTS-006, -009, -011, -012)
  const [correcting, setCorrecting] = useState(null); // document being replaced
  const [correctionReason, setCorrectionReason] = useState("");
  const [reasonFor, setReasonFor] = useState(null);   // { id, action: "decline" | "revoke" }
  const [reason, setReason] = useState("");
  const [askKind, setAskKind] = useState("coggins_eia");
  const [askNote, setAskNote] = useState("");
  const [askDue, setAskDue] = useState("");

  const load = useCallback(() => {
    if (!horseId) return;
    api.get(`/horses/${horseId}/documents`)
      .then((r) => { setData(r.data); setError(null); })
      .catch((e) => {
        if (e?.response?.status === 404) setData(null);
        else setError(e?.response?.data?.detail || "Could not load documents.");
      });
  }, [horseId]);

  useEffect(() => { load(); }, [load]);

  const upload = async (event) => {
    event.preventDefault();
    if (!file) { toast.error("Choose a file."); return; }
    setBusy(true);
    try {
      if (correcting && !correctionReason.trim()) { toast.error("Say why this document is being corrected."); setBusy(false); return; }
      const intent = await api.post(`/horses/${horseId}/documents/upload-intent`, {
        kind: correcting ? correcting.kind : form.kind, filename: file.name, mime_type: file.type || "application/pdf", byte_size: file.size,
        title: form.title || undefined, issued_at: form.issued_at || undefined, expires_at: form.expires_at || undefined,
        issuer: form.issuer || undefined,
        supersedes_document_id: correcting ? correcting.id : undefined,
        correction_reason: correcting ? correctionReason.trim() : undefined,
      });
      const { upload: target, document: doc } = intent.data;
      await putToIntent(target, file);
      const sha256 = await sha256Hex(file);
      await api.post(`/horses/${horseId}/documents/${doc.id}/confirm`, { sha256: sha256 || undefined, byte_size: file.size });
      toast.success(correcting ? "Corrected document added; the previous one is kept as history" : `${file.name} added to ${doc.horse_name || "the horse"}'s documents`);
      setFile(null); setForm((f) => ({ ...f, title: "", issued_at: "", expires_at: "", issuer: "" })); setCorrecting(null); setCorrectionReason("");
      load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error((detail && (detail.message || detail)) || err?.message || "Could not add the document.");
    } finally { setBusy(false); }
  };

  const signedUrl = async (doc) => (await api.get(`/horses/${horseId}/documents/${doc.id}/download`)).data.url;

  const open = async (doc) => {
    try { window.open(await signedUrl(doc), "_blank", "noopener"); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not open the document."); }
  };

  // Sharing for transport, enrolment or competition entry: a short-lived signed
  // link the owner forwards. It expires; there is no durable public link.
  const share = async (doc) => {
    try {
      const url = await signedUrl(doc);
      await navigator.clipboard.writeText(url);
      toast.success("Link copied. It works for 15 minutes.");
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not create a link."); }
  };

  const archive = async (doc) => {
    try { await api.delete(`/horses/${horseId}/documents/${doc.id}`); toast.success("Document removed"); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not remove the document."); }
  };

  const withReason = async () => {
    if (!reasonFor || !reason.trim()) return;
    try {
      await api.post(`/horses/${horseId}/documents/${reasonFor.id}/${reasonFor.action}`, { reason: reason.trim() });
      toast.success(reasonFor.action === "decline" ? "Document declined; the owner has been told" : "Document revoked");
      setReasonFor(null); setReason(""); load();
    } catch (err) { toast.error(err?.response?.data?.detail || "That did not go through."); }
  };
  const ask = async (e) => {
    e.preventDefault();
    try {
      await api.post(`/horses/${horseId}/document-requests`, { kind: askKind, note: askNote.trim() || undefined, due_date: askDue || undefined });
      toast.success("Request sent to the owner"); setAskNote(""); setAskDue(""); load();
    } catch (err) { toast.error(err?.response?.data?.detail || "Could not send the request."); }
  };
  const cancelAsk = async (r) => {
    const why = window.prompt("Why is this request cancelled?");
    if (!why || !why.trim()) return;
    try { await api.post(`/horses/${horseId}/document-requests/${r.id}/cancel`, { reason: why.trim() }); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not cancel the request."); }
  };

  if (!data && !error) return null;
  const items = data?.items || [];
  const labels = data?.kind_labels || {};
  const expired = (d) => d.expiry_state === "expired" || (d.expires_at && new Date(d.expires_at) < new Date());
  const openRequests = (data?.requests || []).filter((r) => r.status === "open");
  const history = data?.history || [];

  return (
    <section data-testid={testid} data-viewer={data?.viewer || ""} className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <FileText className="w-4 h-4 text-equine-lilac" />
          <div className="label-eyebrow">{title}</div>
        </div>
        <span className="text-[10.5px] uppercase tracking-[0.18em] text-equine-platinum/45">Owner's documents</span>
      </div>
      <p className="text-[12px] text-equine-platinum/60 mb-3">
        Coggins or EIA results, certificates of veterinary inspection and vaccination certificates, as issued. Stored copies are not validated by EquineSync. Lab reports and imaging belong to the veterinary record, not here.
      </p>
      {error && <div role="alert" className="text-[12px] text-equine-clay mb-2">{error}</div>}

      {openRequests.length > 0 && (
        <div className="mb-3 rounded-lg border border-equine-amber/30 bg-equine-amber/5 p-3" data-testid={`${testid}-requests`}>
          <div className="text-[11px] uppercase tracking-[0.16em] text-equine-amber mb-1">{data?.viewer === "owner" ? "The barn asked for" : "Asked of the owner"}</div>
          {openRequests.map((r) => (
            <div key={r.id} className="flex items-center justify-between gap-2 text-[12.5px] py-1" data-testid={`${testid}-request-${r.id}`}>
              <div className="text-equine-ivory">{r.kind_label || labels[r.kind] || r.kind}{r.due_date ? ` · by ${fmtDate(r.due_date)}` : ""}{r.note ? <span className="text-equine-platinum/60"> · {r.note}</span> : null}</div>
              {data?.can_upload && <button type="button" onClick={() => { setCorrecting(null); setForm((f) => ({ ...f, kind: r.kind })); }} data-testid={`${testid}-request-upload-${r.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase border border-equine-silver/15 rounded">Upload it</button>}
              {data?.can_request && <button type="button" onClick={() => cancelAsk(r)} data-testid={`${testid}-request-cancel-${r.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase text-equine-platinum/55 border border-equine-silver/15 rounded">Cancel</button>}
            </div>
          ))}
        </div>
      )}

      {data?.can_request && (
        <form onSubmit={ask} className="grid grid-cols-1 md:grid-cols-4 gap-2 mb-4" data-testid={`${testid}-ask-form`}>
          <select value={askKind} onChange={(e) => setAskKind(e.target.value)} className="input-luxe" data-testid={`${testid}-ask-kind`}>
            {(data.kinds || []).map((k) => <option key={k} value={k}>{labels[k] || k}</option>)}
          </select>
          <input value={askNote} onChange={(e) => setAskNote(e.target.value)} placeholder="Note to the owner (optional)" className="input-luxe" data-testid={`${testid}-ask-note`} />
          <label className="text-[11px] text-equine-platinum/60">Needed by<input type="date" value={askDue} onChange={(e) => setAskDue(e.target.value)} className="input-luxe mt-1" data-testid={`${testid}-ask-due`} /></label>
          <div className="flex items-end"><button type="submit" className="btn-secondary text-[12px]" data-testid={`${testid}-ask`}>Ask the owner</button></div>
        </form>
      )}

      {correcting && (
        <div className="mb-2 text-[12px] text-equine-lilac" data-testid={`${testid}-correcting`}>
          Correcting {correcting.title || labels[correcting.kind] || correcting.kind}: the new file replaces it; the previous one stays as history.
          <input value={correctionReason} onChange={(e) => setCorrectionReason(e.target.value)} placeholder="Why (required)" className="input-luxe mt-1" data-testid={`${testid}-correction-reason`} />
          <button type="button" onClick={() => { setCorrecting(null); setCorrectionReason(""); }} className="ml-2 text-[11px] underline">cancel</button>
        </div>
      )}

      {data?.can_upload && (
        <form onSubmit={upload} className="grid grid-cols-1 md:grid-cols-3 gap-2 mb-4" data-testid={`${testid}-form`}>
          <select value={correcting ? correcting.kind : form.kind} disabled={!!correcting} onChange={(e) => setForm({ ...form, kind: e.target.value })} className="input-luxe" data-testid={`${testid}-kind`}>
            {(data.kinds || []).map((k) => <option key={k} value={k}>{labels[k] || k}</option>)}
          </select>
          <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="Title (optional)" className="input-luxe" data-testid={`${testid}-title`} />
          <input value={form.issuer} onChange={(e) => setForm({ ...form, issuer: e.target.value })} placeholder="Issued by (lab or vet, optional)" className="input-luxe" data-testid={`${testid}-issuer`} />
          <label className="text-[11px] text-equine-platinum/60">Issued<input type="date" value={form.issued_at} onChange={(e) => setForm({ ...form, issued_at: e.target.value })} className="input-luxe mt-1" data-testid={`${testid}-issued`} /></label>
          <label className="text-[11px] text-equine-platinum/60">Expires<input type="date" value={form.expires_at} onChange={(e) => setForm({ ...form, expires_at: e.target.value })} className="input-luxe mt-1" data-testid={`${testid}-expires`} /></label>
          <div className="flex items-end gap-2">
            <input type="file" accept={ACCEPT} onChange={(e) => setFile(e.target.files?.[0] || null)} className="text-[12px]" data-testid={`${testid}-file`} />
            <button type="submit" disabled={busy} className="btn-primary text-[12px] disabled:opacity-50" data-testid={`${testid}-upload`}>{busy ? "Adding" : "Add"}</button>
          </div>
        </form>
      )}

      {items.length === 0 ? (
        <div className="text-[12.5px] text-equine-platinum/55 italic" data-testid={`${testid}-empty`}>No documents on file.</div>
      ) : (
        <ul className="space-y-1.5">
          {items.map((d) => (
            <li key={d.id} data-testid={`${testid}-row-${d.id}`} className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 text-[13px] py-2.5 border-b border-equine-silver/5 last:border-b-0">
              <div className="min-w-0">
                <div className="text-equine-ivory">
                  {d.title || d.kind_label}
                  {d.status === "declined" && <span className="ml-2 text-[10.5px] uppercase tracking-[0.14em] text-equine-clay" data-testid={`${testid}-declined-${d.id}`}>declined</span>}
                  {d.expiry_state === "expiring_soon" && <span className="ml-2 text-[10.5px] uppercase tracking-[0.14em] text-equine-amber" data-testid={`${testid}-expiring-${d.id}`}>expires soon</span>}
                  {expired(d) && <span className="ml-2 text-[10.5px] uppercase tracking-[0.14em] text-equine-clay" data-testid={`${testid}-expired-${d.id}`}>expired</span>}
                </div>
                {d.status === "declined" && <div className="text-[11.5px] text-equine-clay" data-testid={`${testid}-decline-reason-${d.id}`}>Declined{d.declined_by_name ? ` by ${d.declined_by_name}` : ""}: {d.decline_reason}</div>}
                {d.correction_reason && <div className="text-[11.5px] text-equine-platinum/55">Correction: {d.correction_reason}</div>}
                <div className="text-[11.5px] text-equine-platinum/55">
                  {d.kind_label}{d.issuer ? ` · ${d.issuer}` : ""}{d.issued_at ? ` · issued ${fmtDate(d.issued_at)}` : ""}
                  {d.expires_at ? <span className={expired(d) ? "text-equine-clay" : ""}>{` · ${expired(d) ? "expired" : "expires"} ${fmtDate(d.expires_at)}`}</span> : null}
                  {d.status !== "uploaded" ? " · upload not finished" : ""}
                  {d.uploaded_by_role === "provider" ? ` · added by ${d.uploaded_by_name || "a provider"}` : ""}
                </div>
              </div>
              <div className="flex gap-2 shrink-0">
                {d.status === "uploaded" && (
                  <>
                    <button type="button" onClick={() => open(d)} data-testid={`${testid}-open-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase border border-equine-silver/15 rounded inline-flex items-center gap-1"><Download className="w-3 h-3" />Open</button>
                    <button type="button" onClick={() => share(d)} data-testid={`${testid}-share-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase border border-equine-silver/15 rounded inline-flex items-center gap-1"><LinkIcon className="w-3 h-3" />Share link</button>
                  </>
                )}
                {data?.can_decline && d.status === "uploaded" && (
                  <button type="button" onClick={() => { setReasonFor({ id: d.id, action: "decline" }); setReason(""); }} data-testid={`${testid}-decline-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase text-equine-clay border border-equine-silver/15 rounded">Decline</button>
                )}
                {data?.can_revoke && (d.status === "uploaded" || d.status === "declined") && (
                  <button type="button" onClick={() => { setReasonFor({ id: d.id, action: "revoke" }); setReason(""); }} data-testid={`${testid}-revoke-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase text-equine-platinum/55 border border-equine-silver/15 rounded">Revoke</button>
                )}
                {data?.can_correct && (d.status === "uploaded" || d.status === "declined") && (
                  <button type="button" onClick={() => { setCorrecting(d); setCorrectionReason(""); }} data-testid={`${testid}-correct-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase border border-equine-silver/15 rounded">Correct</button>
                )}
                {data?.can_archive && (
                  <button type="button" onClick={() => archive(d)} data-testid={`${testid}-archive-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase text-equine-platinum/55 border border-equine-silver/10 rounded inline-flex items-center gap-1"><Trash2 className="w-3 h-3" />Remove</button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      {reasonFor && (
        <div className="mt-3 flex gap-2 items-center" data-testid={`${testid}-reason-box`}>
          <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder={reasonFor.action === "decline" ? "Why it is declined (the owner will read this)" : "Why it is revoked"} className="input-luxe flex-1" data-testid={`${testid}-reason`} />
          <button type="button" disabled={!reason.trim()} onClick={withReason} data-testid={`${testid}-reason-confirm`} className="btn-primary text-[12px] disabled:opacity-40">{reasonFor.action === "decline" ? "Decline" : "Revoke"}</button>
          <button type="button" onClick={() => setReasonFor(null)} className="text-[11px] underline">cancel</button>
        </div>
      )}

      {history.length > 0 && (
        <div className="mt-4" data-testid={`${testid}-history`}>
          <div className="text-[10.5px] uppercase tracking-[0.18em] text-equine-platinum/45 mb-1">History</div>
          {history.map((d) => (
            <div key={d.id} className="text-[11.5px] text-equine-platinum/55 py-1" data-testid={`${testid}-history-${d.id}`}>
              {d.title || d.kind_label} · {d.status === "revoked" ? `revoked${d.revoked_by_name ? ` by ${d.revoked_by_name}` : ""}: ${d.revoke_reason}` : `replaced by a correction${d.superseded_at ? ` on ${fmtDate(d.superseded_at)}` : ""}`}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
