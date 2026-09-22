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
      const intent = await api.post(`/horses/${horseId}/documents/upload-intent`, {
        kind: form.kind, filename: file.name, mime_type: file.type || "application/pdf", byte_size: file.size,
        title: form.title || undefined, issued_at: form.issued_at || undefined, expires_at: form.expires_at || undefined,
        issuer: form.issuer || undefined,
      });
      const { upload: target, document: doc } = intent.data;
      await putToIntent(target, file);
      const sha256 = await sha256Hex(file);
      await api.post(`/horses/${horseId}/documents/${doc.id}/confirm`, { sha256: sha256 || undefined, byte_size: file.size });
      toast.success(`${file.name} added to ${doc.horse_name || "the horse"}'s documents`);
      setFile(null); setForm((f) => ({ ...f, title: "", issued_at: "", expires_at: "", issuer: "" }));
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

  if (!data && !error) return null;
  const items = data?.items || [];
  const labels = data?.kind_labels || {};
  const expired = (d) => d.expires_at && new Date(d.expires_at) < new Date();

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

      {data?.can_upload && (
        <form onSubmit={upload} className="grid grid-cols-1 md:grid-cols-3 gap-2 mb-4" data-testid={`${testid}-form`}>
          <select value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })} className="input-luxe" data-testid={`${testid}-kind`}>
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
                <div className="text-equine-ivory">{d.title || d.kind_label}</div>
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
                {data?.can_archive && (
                  <button type="button" onClick={() => archive(d)} data-testid={`${testid}-archive-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase text-equine-platinum/55 border border-equine-silver/10 rounded inline-flex items-center gap-1"><Trash2 className="w-3 h-3" />Remove</button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
