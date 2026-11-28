// G1 A9 (D-V11, FD-2026-09-20-12): the horse's own documents — Coggins/EIA
// results, CVIs and vaccination certificates. The owner's documents, added by
// the owner or a granted provider, read by the owner, the facility's staff and
// the granted provider, removed by the owner only, never Premium-gated. The
// API says what the viewer may do; this component only renders it.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { FileText, Download, Link as LinkIcon, Trash2 } from "lucide-react";
import { api, fmtDate, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import useRegisteredEditor from "../hooks/useRegisteredEditor";
import usePrivateAttachments from "../hooks/usePrivateAttachments";
import { DOCUMENT_UPLOAD, documentFileProblem, documentUploadHint, storedFileFacts } from "../lib/uploadLimits";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "./onboarding/OperationalRecoveryStatus";
import { CERTIFICATE_DOCUMENT_KIND } from "./CertificateVetName";
import DocumentRemovalConfirm from "./DocumentRemovalConfirm";
import { removedToast } from "../lib/documentRemoval";
import { readFailure } from "../lib/readFailure";
import ReadProblem from "./ReadProblem";
import SignInAgain from "./SignInAgain";


// FF-10-R007 slice 3 (CARE_DOCUMENT_REVIEW_ENABLED): where a document stands, as the API reports it. A document from
// before the lane has no review and reads "Not reviewed". Accepting means it was received and its dates recorded.
// FF-31-R012: each row's buttons name the document they act on.
const docName = (d) => d.title || d.kind_label || d.filename || "document";

// FD11: where a previous owner's filename is withheld, the server names the file (kind and date); use that name.
const savedName = (response) => {
  const header = response?.headers?.["content-disposition"] || "";
  const match = /filename\*=UTF-8''([^;]+)/i.exec(header);
  try { return match ? decodeURIComponent(match[1]) : null; } catch { return null; }
};

const reviewText = (d) => {
  if (d.review?.state === "accepted") return `Reviewed by ${d.review.reviewed_by_name || "barn staff"}${d.review.reviewed_at ? ` on ${fmtDate(d.review.reviewed_at)}` : ""}`;
  if (d.review?.state === "awaiting") return "Awaiting review";
  return "Not reviewed";
};

// Founder, 7 Nov 2026 (D-V11): who filed a document for the owner is never hidden from them.
// FD11 (founder, 10 Nov 2026): a horse's documents follow it, keeping who filed each one and when. The server leaves
// out a previous owner's name when they were a minor or filed for one.
export const addedBy = (d) => {
  if (d.filed_by_previous_owner) {
    const when = d.uploaded_at || d.created_at;
    return ` · filed by a previous owner${d.uploaded_by_name ? `, ${d.uploaded_by_name},` : ""}${when ? ` on ${fmtDate(when)}` : ""}`;
  }
  if (d.uploaded_by_role === "provider") return ` · added by ${d.uploaded_by_name || "a provider"}`;
  if (d.uploaded_by_role === "facility") return ` · filed by ${d.uploaded_by_name || "barn staff"} (barn staff${d.uploaded_by_barn_name ? `, ${d.uploaded_by_barn_name}` : ""})`;
  return "";
};

export const revokedBy = (d) => {
  if (d.revoked_by_previous_owner) return ` by a previous owner${d.revoked_by_name ? `, ${d.revoked_by_name}` : ""}`;
  return d.revoked_by_name ? ` by ${d.revoked_by_name}` : "";
};

export default function HorseDocumentsSection(props) {
  const {user}=useAuth();const barn=activeBarn?.get?.()||user?.barn_id||user?.primary_barn_id;
  return <HorseDocumentsWorkspace key={JSON.stringify([user?.id,barn,props.horseId,user?.role])} {...props} />;
}
function HorseDocumentsWorkspace({ horseId, testid = "horse-documents", title = "Horse documents" }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [pending, setPending] = useState(Boolean(horseId));   // a read is in flight: the first says loading, a retry says so
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ kind: "coggins_eia", title: "", issued_at: "", expires_at: "", issuer: "", expiry: "", certificate_job_id: "" });
  const [accepting, setAccepting] = useState(null);   // the id of the document being accepted
  const [file, setFile] = useState(null);
  // G1 WS-E documents: requests, decline, revoke, correction (ES-FEAT-DOCUMENTS-006, -009, -011, -012)
  const [correcting, setCorrecting] = useState(null); // document being replaced
  const [correctionReason, setCorrectionReason] = useState("");
  const [reasonFor, setReasonFor] = useState(null);   // { id, action: "decline" | "revoke" }
  const [removing, setRemoving] = useState(null);     // the document whose removal is being confirmed
  const [removingBusy, setRemovingBusy] = useState(false);
  const sectionRef = useRef(null);                    // where focus goes once a removed row is gone
  const [reason, setReason] = useState("");
  const [askKind, setAskKind] = useState("coggins_eia");
  const [askNote, setAskNote] = useState("");
  const [askDue, setAskDue] = useState("");

  // Every open question that names a document: closed when the documents can no longer be shown.
  const closeOpen=useCallback(()=>{setAccepting(null);setReasonFor(null);setReason("");setCorrecting(null);setCorrectionReason("");setRemoving(null);setRemovingBusy(false);},[]);
  const scope=useOperationalContext(()=>{setData(null);setError(null);setPending(false);setFile(null);setBusy(false);closeOpen();setAskNote("");setAskDue("");});
  const files=usePrivateAttachments({adapter:"document_editor_upload",subjectId:horseId,sourceVersion:"everyday-editor:v1",enabled:Boolean(data?.can_upload)});
  const {expiry,certificate_job_id,...plainForm}=form;   // "expiry" goes only where review is on and it is stated: elsewhere it is refused, and a blank one would mark the form edited
  // A correction keeps the document's kind, whatever the form last held (the server refuses any other).
  const uploadValue={...plainForm,...(correcting?{kind:correcting.kind}:{}),...(data?.review_required&&expiry?{expiry}:{}),...(certificate_job_id?{certificate_job_id}:{}),supersedes_document_id:correcting?.id||"",correction_reason:correctionReason};
  const setUploadValue=value=>{setForm({kind:value.kind||"coggins_eia",title:value.title||"",issued_at:value.issued_at||"",expires_at:value.expires_at||"",issuer:value.issuer||"",expiry:value.expiry||"",certificate_job_id:value.certificate_job_id||""});setCorrecting(value.supersedes_document_id?{id:value.supersedes_document_id,kind:value.kind}:null);setCorrectionReason(value.correction_reason||"");};
  const uploadEditor=useRegisteredEditor({adapter:"document_editor_upload",subjectId:horseId,form:uploadValue,setForm:setUploadValue,emptyForm:{kind:"coggins_eia",title:"",issued_at:"",expires_at:"",issuer:"",supersedes_document_id:"",correction_reason:""},enabled:Boolean(data?.can_upload),label:"Horse document",onSuccess:()=>{setFile(null);files.clearDisplay();load();}});
  const requestEditor=useRegisteredEditor({adapter:"document_editor_request",subjectId:horseId,form:{kind:askKind,note:askNote,due_date:askDue},setForm:value=>{setAskKind(value.kind||"coggins_eia");setAskNote(value.note||"");setAskDue(value.due_date||"");},emptyForm:{kind:"coggins_eia",note:"",due_date:""},enabled:Boolean(data?.can_request),label:"Document request",onSuccess:()=>load()});
  const reasonEditor=useRegisteredEditor({adapter:"document_editor_reason",subjectId:horseId,form:{reason,action:reasonFor?.action||"",document_id:reasonFor?.id||""},setForm:value=>{setReason(value.reason||"");setReasonFor(value.document_id?{id:value.document_id,action:value.action}:null);},emptyForm:{reason:"",action:"",document_id:""},enabled:Boolean(data?.can_decline||data?.can_revoke||data?.can_request),label:"Document reason",onSuccess:()=>load()});

  const {capture: captureScope, requestConfig: scopedRequestConfig}=scope;
  // Vet's names this person typed on AI drafts and hasn't used: offered, never applied, as the form may hold something else.
  // Using one links it, so the server spends it on this document. A failed read costs only the offer; the box still takes a name.
  const [typedNames,setTypedNames]=useState([]);
  useEffect(()=>{
    if(!data?.can_upload)return;
    const current=captureScope();
    Promise.resolve(api.get("/ai/draft-jobs/certificate-answers",scopedRequestConfig))
      .then(response=>{if(current())setTypedNames(Array.isArray(response?.data?.answers)?response.data.answers:[]);})
      .catch(()=>{if(current())setTypedNames([]);});
  },[data,captureScope,scopedRequestConfig]);
  const offered=typedNames.filter(row=>row.job_id!==form.certificate_job_id&&(!correcting||CERTIFICATE_DOCUMENT_KIND[row.certificate_type]===correcting.kind));
  const pickTypedName=row=>setForm(value=>({...value,kind:CERTIFICATE_DOCUMENT_KIND[row.certificate_type]||value.kind,issuer:row.veterinarian_name,certificate_job_id:row.job_id}));
  // FF-01-R006: `error` is why the last read didn't answer ("failed" or "refused"). Only the latest read counts. A 404
  // still hides the section (the viewer may not see this horse). A refusal takes the rows away and closes every open
  // question that names a document. A failure keeps the rows, marked stale. One horse per workspace (its key names the
  // horse), so another horse's rows are never shown here.
  // FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): a 401 means the sign-in has ended (`error` is "signedOut"). Like a
  // refusal it takes the rows away and closes every open question; the section then says to sign in again, with no
  // "could not be loaded" and no Try again.
  const latest = useRef(0);
  const load = useCallback(() => {
    if (!horseId) return;
    const seq = ++latest.current;
    const current=captureScope();
    const mine = () => current() && seq === latest.current;
    setPending(true);
    api.get(`/horses/${horseId}/documents`,scopedRequestConfig)
      .then((r) => { if(mine()){setData(r.data);setError(null);setPending(false);} })
      .catch((e) => {
        if(!mine())return;
        setPending(false);
        const kind = e?.response?.status === 404 ? "hidden" : readFailure(e);
        if (kind !== "failed") { setData(null); closeOpen(); }
        setError(kind === "hidden" ? null : kind);
      });
  }, [horseId,scopedRequestConfig,captureScope,closeOpen]);

  useEffect(() => { load(); }, [load]);
  // A link to this section (the document review queue's) lands on it once it has loaded.
  const loaded=Boolean(data);
  useEffect(()=>{if(loaded&&window.location.hash===`#${testid}`)document.getElementById(testid)?.scrollIntoView?.({block:"start"});},[loaded,testid]);

  const upload = async (event) => {
    event.preventDefault();
    const selected=file||files.files[0];
    if (!selected) { toast.error("Choose a file."); return; }
    if(correcting&&!correctionReason.trim()){toast.error("Say why this document is being corrected.");return;}
    if(data?.review_required&&!form.issued_at){toast.error("Give the date the document was issued.");return;}
    if(data?.review_required&&!form.expires_at&&form.expiry!=="unknown"){toast.error("Give the expiry date, or say the expiry is unknown.");return;}
    const current=scope.capture();setBusy(true);
    try {
      await files.sync();
      if(!current())return;
      const result=await uploadEditor.execute("attach",{...uploadValue,private_draft_id:files.draftId,private_attachment_id:selected.attachment_id});
      if(result&&current())toast.success("Document added; stored copies are not validated by EquineSync.");
    } catch(err){if(current())toast.error(err.message||"The document remains private; its attachment was not confirmed.");}
    finally{if(current())setBusy(false);}
  };

  const download = async doc => {
    const current=scope.capture();const response=await api.get(`/horses/${horseId}/documents/${doc.id}/download`,{...scope.requestConfig,responseType:"blob"});
    if(!current())return null;
    if(response.data?.url)return {url:response.data.url,temporary:false};
    if(response.data.type?.includes("application/json"))return {url:JSON.parse(await response.data.text()).url,temporary:false};
    return {url:URL.createObjectURL(response.data),temporary:true,name:savedName(response)};
  };
  const open=async doc=>{try{const result=await download(doc);if(!result)return;const link=document.createElement("a");link.href=result.url;link.download=doc.filename||result.name||"horse-document";link.click();if(result.temporary)URL.revokeObjectURL(result.url);}catch(err){toast.error("Could not open the document.");}};
  const share=async doc=>{const current=scope.capture();try{const response=await api.post(`/horses/${horseId}/documents/${doc.id}/share`,{},scope.requestConfig);if(!current())return;await navigator.clipboard.writeText(response.data.url);if(current())toast.success("Link copied. It works for 15 minutes.");}catch{if(current())toast.error("Could not create a link.");}};

  // FF-31-R010: one file listing every original this reader can download, with
  // checksums and expiring links, and every document left out with the reason.
  const exportAll = async () => {
    const current=scope.capture();
    try {
      const r=await api.get(`/horses/${horseId}/documents/export-manifest`,scope.requestConfig);
      if(!current())return;
      const blob=new Blob([JSON.stringify(r.data,null,2)],{type:"application/json"});
      const url=URL.createObjectURL(blob);const link=document.createElement("a");
      link.href=url;link.download=`${(r.data.horse?.name||"horse").replace(/[^A-Za-z0-9_-]+/g,"-")}-documents.json`;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
      toast.success(`${r.data.counts.included} documents listed, ${r.data.counts.omitted} left out with reasons. Links in the file work for 15 minutes.${r.data.complete===false?" Only the newest documents fit in this file.":""}`);
    } catch { if(current())toast.error("Could not export the documents."); }
  };

  const archive = async (doc) => {
    setRemovingBusy(true);
    try { await api.delete(`/horses/${horseId}/documents/${doc.id}`,scope.requestConfig); setRemoving(null); sectionRef.current?.focus(); toast.success(removedToast("Remove")); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "Could not remove the document."); }
    finally { setRemovingBusy(false); }
  };

  const withReason = async () => {
    if(!reasonFor||!reason.trim())return;
    const result=await reasonEditor.execute(reasonFor.action,{document_id:reasonFor.id,reason:reason.trim()});
    if(result)toast.success("Document action recorded.");
  };
  // One tap with nothing typed, so no draft: every attempt has its own request and the list is read again afterwards.
  // A reply that never arrives is safe to repeat: the server refuses a second acceptance, and the list shows the first.
  const accept=async d=>{
    if(accepting)return;
    const current=scope.capture();setAccepting(d.id);
    try{
      const r=await api.post("/editor-commands/document_editor_review/accept",{request_id:`accept-${Date.now()}-${Math.random().toString(36).slice(2,10)}`,base_version:"new",
        context:{subject_id:horseId,source_version:"everyday-editor:v1"},data:{document_id:d.id,uploaded_at:d.uploaded_at,sha256:d.sha256??null}},scope.requestConfig);
      if(!current())return;
      const review=r.data?.result?.review;
      if(r.data?.state!=="completed")toast.error("This could not be confirmed. Check the document below.");
      else if(review==="accepted")toast.success("Document accepted as reviewed.");
      else if(review==="already_accepted")toast("This document was already accepted.");
      else toast.error("This document changed. Check it again.");
    }catch(err){
      const detail=err?.response?.data?.detail;
      if(current())toast.error(detail?.message||(typeof detail==="string"?detail:"This could not be confirmed. Check the document below."));
    }finally{if(current()){setAccepting(null);load();}}
  };
  const ask=async e=>{e.preventDefault();const result=await requestEditor.execute("request",{kind:askKind,note:askNote,due_date:askDue});if(result)toast.success("Document request recorded.");};
  const cancelAsk=r=>{setReasonFor({id:r.id,action:"cancel"});setReason("");};

  if (!data && !error) {
    // The first read is still out (a 404 that answers later hides the section, as before).
    return pending ? <div role="status" className="text-[12.5px] text-equine-inkMuted py-2" data-testid={`${testid}-loading`}>Loading documents…</div> : null;
  }
  const items = data?.items || [];
  const labels = data?.kind_labels || {};
  const expired = (d) => d.expiry_state === "expired" || (d.expires_at && new Date(d.expires_at) < new Date());
  const openRequests = (data?.requests || []).filter((r) => r.status === "open");
  const history = data?.history || [];

  return (
    <section ref={sectionRef} tabIndex={-1} id={testid} data-testid={testid} data-viewer={data?.viewer || ""} className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <FileText className="w-4 h-4 text-equine-lilac" />
          <div className="label-eyebrow">{title}</div>
        </div>
        <span className="flex items-center gap-3">
          {data?.can_export && <button type="button" onClick={exportAll} data-testid={`${testid}-export`} className="text-[12px] underline text-equine-ink">Export documents</button>}
          <span className="text-[10.5px] uppercase tracking-[0.18em] text-equine-inkMuted">Owner's documents</span>
        </span>
      </div>
      <p className="text-[12px] text-equine-inkMuted mb-3">
        Coggins or EIA results, certificates of veterinary inspection and vaccination certificates, as issued. Stored copies are not validated by EquineSync. Lab reports and imaging belong to the veterinary record, not here.
      </p>
      {data?.can_upload && <OperationalRecoveryStatus editor={uploadEditor} />}
      {data?.can_request && <OperationalRecoveryStatus editor={requestEditor} />}
      {reasonFor && <OperationalRecoveryStatus editor={reasonEditor} />}
      {files.error && <p role="alert">{files.error}</p>}
      {error === "signedOut" && <SignInAgain testid={testid} />}
      {error && error !== "signedOut" && <ReadProblem kind={error} what="Documents" testid={testid} stale={error === "failed" && Boolean(data)} onRetry={load} retrying={pending} />}

      {openRequests.length > 0 && (
        <div className="mb-3 rounded-lg border border-equine-amber/30 bg-equine-amber/5 p-3" data-testid={`${testid}-requests`}>
          <div className="text-[11px] uppercase tracking-[0.16em] text-equine-clay mb-1">{data?.viewer === "owner" || data?.viewer === "minor_owner" ? "The barn asked for" : "Asked of the owner"}</div>
          {openRequests.map((r) => (
            <div key={r.id} className="flex items-center justify-between gap-2 text-[12.5px] py-1" data-testid={`${testid}-request-${r.id}`}>
              <div className="text-equine-ivory">{r.kind_label || labels[r.kind] || r.kind}{r.due_date ? ` · by ${fmtDate(r.due_date)}` : ""}{r.note ? <span className="text-equine-inkMuted"> · {r.note}</span> : null}</div>
              {data?.can_upload && <button type="button" onClick={() => { setCorrecting(null); setForm((f) => ({ ...f, kind: r.kind })); }} data-testid={`${testid}-request-upload-${r.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase border border-equine-silver/15 rounded">Upload it</button>}
              {data?.can_request && <button type="button" onClick={() => cancelAsk(r)} data-testid={`${testid}-request-cancel-${r.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase text-equine-inkMuted border border-equine-silver/15 rounded">Cancel</button>}
            </div>
          ))}
        </div>
      )}

      {data?.can_request && (
        <fieldset disabled={requestEditor.disabled}><form onSubmit={ask} className="grid grid-cols-1 md:grid-cols-4 gap-2 mb-4" data-testid={`${testid}-ask-form`}>
          <select value={askKind} onChange={(e) => setAskKind(e.target.value)} className="input-luxe" data-testid={`${testid}-ask-kind`}>
            {(data.kinds || []).map((k) => <option key={k} value={k}>{labels[k] || k}</option>)}
          </select>
          <input value={askNote} onChange={(e) => setAskNote(e.target.value)} placeholder="Note to the owner (optional)" className="input-luxe" data-testid={`${testid}-ask-note`} />
          <label className="text-[11px] text-equine-inkMuted">Needed by<input type="date" value={askDue} onChange={(e) => setAskDue(e.target.value)} className="input-luxe mt-1" data-testid={`${testid}-ask-due`} /></label>
          <div className="flex items-end"><button type="submit" className="btn-secondary text-[12px]" disabled={requestEditor.disabled} data-testid={`${testid}-ask`}>Ask the owner</button></div>
        </form></fieldset>
      )}

      {correcting && (
        <div className="mb-2 text-[12px] text-equine-ink" data-testid={`${testid}-correcting`}>
          Correcting {correcting.title || labels[correcting.kind] || correcting.kind}: the new file replaces it; the previous one stays as history.
          <input disabled={uploadEditor.disabled} value={correctionReason} onChange={(e) => setCorrectionReason(e.target.value)} placeholder="Why (required)" className="input-luxe mt-1" data-testid={`${testid}-correction-reason`} />
          <button type="button" onClick={() => { setCorrecting(null); setCorrectionReason(""); }} className="ml-2 text-[11px] underline">cancel</button>
        </div>
      )}

      {data?.can_upload && offered.length>0 && <div className="mb-2 text-[12px] text-equine-inkMuted" data-testid={`${testid}-typed-names`}>
        <p>Vet's names you typed on AI drafts. Using one also sets the document type.</p>
        {offered.map(row=><button type="button" key={row.job_id} onClick={()=>pickTypedName(row)} className="btn-secondary text-[12px] min-h-11 mr-2 mt-1" data-testid={`${testid}-typed-name-${row.job_id}`}>{labels[CERTIFICATE_DOCUMENT_KIND[row.certificate_type]]||"Certificate"}: {row.veterinarian_name}, typed {fmtDate(row.typed_at)}</button>)}
      </div>}
      {data?.can_upload && (
        <fieldset disabled={busy || uploadEditor.disabled}><form onSubmit={upload} className="grid grid-cols-1 md:grid-cols-3 gap-2 mb-4" data-testid={`${testid}-form`}>
          <select value={correcting ? correcting.kind : form.kind} disabled={!!correcting} onChange={(e) => setForm({ ...form, kind: e.target.value })} className="input-luxe" data-testid={`${testid}-kind`}>
            {(data.kinds || []).map((k) => <option key={k} value={k}>{labels[k] || k}</option>)}
          </select>
          <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="Title (optional)" className="input-luxe" data-testid={`${testid}-title`} />
          <input value={form.issuer} onChange={(e) => setForm({ ...form, issuer: e.target.value, certificate_job_id: "" })} placeholder="Issued by (lab or vet, optional)" className="input-luxe" data-testid={`${testid}-issuer`} />
          <label className="text-[11px] text-equine-inkMuted">Issued{data?.review_required ? " (required)" : ""}<input type="date" required={Boolean(data?.review_required)} value={form.issued_at} onChange={(e) => setForm({ ...form, issued_at: e.target.value })} className="input-luxe mt-1" data-testid={`${testid}-issued`} /></label>
          <label className="text-[11px] text-equine-inkMuted">Expires<input type="date" disabled={Boolean(data?.review_required) && form.expiry === "unknown"} value={form.expires_at} onChange={(e) => setForm({ ...form, expires_at: e.target.value })} className="input-luxe mt-1" data-testid={`${testid}-expires`} />
          </label>
          {data?.review_required && <label className="text-[11px] text-equine-inkMuted flex items-center gap-1.5 min-h-9"><input type="checkbox" checked={form.expiry === "unknown"} onChange={(e) => setForm({ ...form, expiry: e.target.checked ? "unknown" : "", expires_at: e.target.checked ? "" : form.expires_at })} data-testid={`${testid}-expiry-unknown`} /> Expiry unknown</label>}
          <div className="flex items-end gap-2">
            <input type="file" accept={DOCUMENT_UPLOAD.accept} aria-label={`Document file (${documentUploadHint})`} aria-describedby={`${testid}-file-hint`} disabled={!files.ready || files.busy} onChange={async e=>{const chosen=e.target.files?.[0];e.target.value="";const problem=documentFileProblem(chosen);if(problem){toast.error(problem);return;}if(chosen){try{setFile(await files.preserve(chosen));}catch(err){toast.error(err.message);}}}} className="text-[12px]" data-testid={`${testid}-file`} />
            <button type="submit" disabled={busy || uploadEditor.disabled || files.busy} className="btn-primary text-[12px] disabled:opacity-50" data-testid={`${testid}-upload`}>{busy ? "Adding" : "Add"}</button>
          </div>
          <p id={`${testid}-file-hint`} className="md:col-span-3 text-[11px] text-equine-inkMuted" data-testid={`${testid}-file-hint`}>{documentUploadHint}</p>
        </form></fieldset>
      )}

      {files.files.length>0&&<div className="text-sm" data-testid={`${testid}-held-files`}>{files.files.map((item,index)=><div key={item.attachment_id}>{item.name} · {item.state==="ready"?"Privately preserved":"Device copy; synchronization pending"}{(file?file.attachment_id===item.attachment_id:index===0)?<span className="ml-2" data-testid={`${testid}-file-to-add`}>Add will use this file</span>:<button type="button" className="ml-2 underline" onClick={()=>setFile(item)}>Use this file</button>}</div>)}</div>}
      {!data ? null : items.length === 0 ? (
        <div className="text-[12.5px] text-equine-inkMuted italic" data-testid={`${testid}-empty`}>No documents on file.</div>
      ) : (
        <ul className="space-y-1.5">
          {items.map((d) => (
            <li key={d.id} data-testid={`${testid}-row-${d.id}`} className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 text-[13px] py-2.5 border-b border-equine-silver/5 last:border-b-0">
              <div className="min-w-0">
                <div className="text-equine-ivory">
                  {d.title || d.kind_label}
                  {d.status === "declined" && <span className="ml-2 text-[10.5px] uppercase tracking-[0.14em] text-equine-clay" data-testid={`${testid}-declined-${d.id}`}>declined</span>}
                  {d.expiry_state === "expiring_soon" && <span className="ml-2 text-[10.5px] uppercase tracking-[0.14em] text-equine-clay" data-testid={`${testid}-expiring-${d.id}`}>expires soon</span>}
                  {expired(d) && <span className="ml-2 text-[10.5px] uppercase tracking-[0.14em] text-equine-clay" data-testid={`${testid}-expired-${d.id}`}>expired</span>}
                </div>
                {d.status === "declined" && <div className="text-[11.5px] text-equine-clay" data-testid={`${testid}-decline-reason-${d.id}`}>Declined{d.declined_by_name ? ` by ${d.declined_by_name}` : ""}: {d.decline_reason}</div>}
                {d.correction_reason && <div className="text-[11.5px] text-equine-inkMuted">Correction: {d.correction_reason}</div>}
                <div className="text-[11.5px] text-equine-inkMuted">
                  {d.kind_label}{d.issuer ? ` · ${d.issuer}${d.issuer_entry === "typed" ? " (as typed)" : ""}` : ""}{d.issued_at ? ` · issued ${fmtDate(d.issued_at)} (as entered)` : ""}
                  {d.expires_at ? <span className={expired(d) ? "text-equine-clay" : ""}>{` · ${expired(d) ? "expired" : "expires"} ${fmtDate(d.expires_at)}`}</span> : null}
                  {data?.review_required && !d.issued_at ? " · issue date not given" : ""}
                  {data?.review_required && !d.expires_at ? (d.expiry === "unknown" ? " · expiry unknown" : " · expiry not given") : ""}
                  {d.status !== "uploaded" ? " · upload not finished" : ""}
                  {addedBy(d)}
                </div>
                {(storedFileFacts(d) || d.uploaded_at) && <div className="text-[11.5px] text-equine-inkMuted" data-testid={`${testid}-stored-${d.id}`}>{storedFileFacts(d)}{storedFileFacts(d) && d.uploaded_at ? " · " : ""}{d.uploaded_at ? `received ${fmtDate(d.uploaded_at)}` : ""}</div>}
                {data?.review_required && d.status === "uploaded" && <div className="text-[11.5px] text-equine-ink" data-testid={`${testid}-review-${d.id}`}>{reviewText(d)}</div>}
              </div>
              <div className="flex gap-2 shrink-0">
                {d.status === "uploaded" && (
                  <>
                    <button type="button" onClick={() => open(d)} aria-label={`Open ${docName(d)}`} data-testid={`${testid}-open-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase border border-equine-silver/15 rounded inline-flex items-center gap-1"><Download className="w-3 h-3" />Open</button>
                    {data?.viewer !== "minor_owner" && <button type="button" onClick={() => share(d)} aria-label={`Share link to ${docName(d)}`} data-testid={`${testid}-share-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase border border-equine-silver/15 rounded inline-flex items-center gap-1"><LinkIcon className="w-3 h-3" />Share link</button>}
                  </>
                )}
                {data?.can_review && d.status === "uploaded" && d.review?.state !== "accepted" && !d.filed_by_viewer && (
                  <button type="button" disabled={Boolean(accepting)} onClick={() => accept(d)} aria-label={`Accept ${docName(d)}`} data-testid={`${testid}-accept-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase text-equine-ink border border-equine-sage/30 rounded disabled:opacity-40">Accept</button>
                )}
                {data?.can_decline && d.status === "uploaded" && !d.filed_by_viewer && (
                  <button type="button" onClick={() => { setReasonFor({ id: d.id, action: "decline" }); setReason(""); }} aria-label={`Decline ${docName(d)}`} data-testid={`${testid}-decline-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase text-equine-clay border border-equine-silver/15 rounded">Decline</button>
                )}
                {data?.can_revoke && (d.status === "uploaded" || d.status === "declined") && (
                  <button type="button" onClick={() => { setReasonFor({ id: d.id, action: "revoke" }); setReason(""); }} aria-label={`Revoke ${docName(d)}`} data-testid={`${testid}-revoke-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase text-equine-inkMuted border border-equine-silver/15 rounded">Revoke</button>
                )}
                {data?.can_correct && (d.status === "uploaded" || d.status === "declined") && (!data.can_correct_staff_filed_only || d.staff_may_correct) && (
                  <button type="button" onClick={() => { setCorrecting(d); setCorrectionReason(""); }} aria-label={`Correct ${docName(d)}`} data-testid={`${testid}-correct-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase border border-equine-silver/15 rounded">Correct</button>
                )}
                {data?.can_archive && (
                  <button type="button" onClick={() => setRemoving(d)} aria-label={`Remove ${docName(d)}`} data-testid={`${testid}-archive-${d.id}`} className="min-h-9 px-2 text-[10.5px] tracking-[0.16em] uppercase text-equine-inkMuted border border-equine-silver/10 rounded inline-flex items-center gap-1"><Trash2 className="w-3 h-3" />Remove</button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      {removing && (
        <DocumentRemovalConfirm key={removing.id} testid={`${testid}-remove-confirm`} name={removing.title || removing.kind_label || removing.filename} verb="Remove"
          busy={removingBusy} onConfirm={() => archive(removing)} onCancel={() => setRemoving(null)} />
      )}

      {reasonFor && (
        <div className="mt-3 flex gap-2 items-center" data-testid={`${testid}-reason-box`}>
          <input disabled={reasonEditor.disabled} value={reason} onChange={(e) => setReason(e.target.value)} placeholder={reasonFor.action === "decline" ? "Why it is declined (the owner will read this)" : "Why it is revoked"} className="input-luxe flex-1" data-testid={`${testid}-reason`} />
          <button type="button" disabled={!reason.trim() || reasonEditor.disabled} onClick={withReason} data-testid={`${testid}-reason-confirm`} className="btn-primary text-[12px] disabled:opacity-40">{reasonFor.action === "decline" ? "Decline" : "Revoke"}</button>
          <button type="button" onClick={() => setReasonFor(null)} className="text-[11px] underline">cancel</button>
        </div>
      )}

      {history.length > 0 && (
        <div className="mt-4" data-testid={`${testid}-history`}>
          <div className="text-[10.5px] uppercase tracking-[0.18em] text-equine-inkMuted mb-1">History</div>
          {history.map((d) => (
            <div key={d.id} className="text-[11.5px] text-equine-inkMuted py-1" data-testid={`${testid}-history-${d.id}`}>
              {d.title || d.kind_label}{d.issuer ? ` · ${d.issuer}${d.issuer_entry === "typed" ? " (as typed)" : ""}` : ""}{addedBy(d)} · {d.status === "revoked" ? `revoked${revokedBy(d)}: ${d.revoke_reason}` : `replaced by a correction${d.superseded_at ? ` on ${fmtDate(d.superseded_at)}` : ""}`}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
