// FD-2026-09-09-28 (G1 A8): the owner sees every provider report on their
// horse; the facility's staff see them under health:read. Read-only: the
// provider who uploaded a report is the only one who can archive it.
import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { FileText, Download } from "lucide-react";
import { api, fmtDate, activeBarn } from "../lib/api";

import {useAuth} from "../context/AuthContext";
import {useOperationalContext} from "../hooks/useOperationalRecovery";
import {openProtectedFile} from "../lib/openProtectedFile";
import {readRefusal} from "../lib/refusalDetail";

const KIND_LABEL = { vet_report: "Vet report", farrier_report: "Farrier report", lab_result: "Lab result",
  treatment_plan: "Treatment plan", invoice_attachment: "Invoice attachment", other: "Other" };

const STORED = "This report's stored file could not be read, so it was not opened. Ask the provider who filed it for the file.";
const LATER = "This report cannot be opened right now. Try again later.";

export default function ProviderDocumentsList(props) {const {user}=useAuth();return <ProviderDocumentsWorkspace key={JSON.stringify([user?.id,activeBarn.get(),props.horseId])} {...props}/>;}
function ProviderDocumentsWorkspace({horseId,testid="provider-documents-list",title="Provider reports"}) {
  const [data, setData] = useState(null);
  const scope=useOperationalContext(()=>setData(null));const {capture,requestConfig}=scope;
  const load = useCallback(() => {
    const current=capture();
    if (!horseId) return;
    api.get(`/horses/${horseId}/provider-documents`,requestConfig).then((r) => {if(current())setData(r.data);}).catch(() => {if(current())setData(null);});
  }, [horseId,capture,requestConfig]);
  useEffect(() => { load(); }, [load]);
  // The file is asked for as a blob (lib/openProtectedFile), so the body of a refused Open arrives as one and is read
  // (lib/refusalDetail) before anything is said. A route's refusal is a sentence, and is shown. A coded refusal is the
  // stored file's reader's (core/recovery_attachments.py, core/input_recovery.py): its words speak of drafts, retained
  // bytes and unsaved input, which mean nothing to someone opening a report, so it is said in this list's words. A
  // body with neither, or no answer at all, gets the list's own sentence. The list can leave the page meanwhile.
  const open = async (doc) => {
    const current=capture();
    try { await openProtectedFile(`/horses/${horseId}/provider-documents/${doc.id}/download`,doc.filename,{requestConfig,current}); }
    catch (err) { const said=await readRefusal(err); if(current())toast.error(said.sentence || (said.code ? (err?.response?.status===503 ? LATER : STORED) : "Could not open the report.")); }
  };
  if (!data || (data.items || []).length === 0) return null;
  return (
    <section data-testid={testid} data-viewer={data.viewer || ""} className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4">
      <div className="flex items-center gap-2 mb-2">
        <FileText className="w-4 h-4 text-equine-lilac" />
        <div className="label-eyebrow">{title}</div>
      </div>
      <p className="text-[12px] text-equine-inkMuted mb-3">Reports and results your providers have filed on this horse. Only the provider who filed one can remove it.</p>
      <ul className="space-y-1.5">
        {data.items.map((d) => (
          <li key={d.id} data-testid={`${testid}-row-${d.id}`} className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 text-[13px] py-2.5 border-b border-equine-silver/5 last:border-b-0">
            <div className="min-w-0">
              <div className="text-equine-ivory">{d.title || d.filename}</div>
              <div className="text-[11.5px] text-equine-inkMuted">{KIND_LABEL[d.kind] || d.kind}{d.provider_name ? ` · ${d.provider_name}` : ""}{d.uploaded_at ? ` · ${fmtDate(d.uploaded_at)}` : ""}</div>
            </div>
            <button type="button" onClick={() => open(d)} data-testid={`${testid}-open-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase border border-equine-silver/15 rounded inline-flex items-center gap-1 shrink-0"><Download className="w-3 h-3" />Open</button>
          </li>
        ))}
      </ul>
    </section>
  );
}
