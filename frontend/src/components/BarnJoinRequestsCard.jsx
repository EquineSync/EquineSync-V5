import useCareEditor from "../hooks/useCareEditor";
import useCareRead from "../hooks/useCareRead";
import CareEditorStatus from "./CareEditorStatus";
// FD-2026-10-02-44: requests to join this barn made before 21n (founder, 15 Nov
// 2026: nobody asks any more; a barn's invitation brings people in). Management
// may decline one; none can be approved (approvable is false).
import React, { useCallback, useEffect, useState } from "react";
import { UserPlus } from "lucide-react";
import { toast } from "sonner";
import { fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

const label = (v) => String(v || "").replace(/_/g, " ");

export default function BarnJoinRequestsCard({ className = "" }) {
  const [data, setData] = useState(null);
  const read=useCareRead(()=>setData(null));
  const load = useCallback(() => read("/barn-join-requests").then((r) => setData(r.data)).catch(() => setData(null)), [read]);
  useEffect(() => { load(); }, [load]);
  if (!data) return null;


  return (
    <Card className={className} data-testid="barn-join-requests-card">
      <div className="label-eyebrow">Membership</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><UserPlus className="w-5 h-5 text-equine-lilac" /> Requests to join</h3>
      <p className="text-equine-inkMuted text-[13.5px] mt-2 max-w-xl">Requests people made before barns moved to invitation only. They can no longer be approved: decline them, or invite the person by email.</p>
      {data.pending.length === 0 && <div className="text-[12.5px] text-equine-inkMuted mt-3" data-testid="barn-join-requests-empty">No requests waiting.</div>}
      {data.pending.map((r) => <JoinDecision key={r.id} req={r} onSaved={load} />)}
      {data.answered.length > 0 && (
        <div className="mt-4">
          <div className="label-eyebrow mb-1">Answered</div>
          {data.answered.slice(0, 10).map((r) => (
            <div key={r.id} className="py-2 hairline flex items-center justify-between gap-3 text-[13px] text-equine-inkMuted">
              <span>{r.requester_name} · {label(r.role)}</span><StatusPill tone={r.status === "approved" ? "success" : "neutral"}>{label(r.status)}</StatusPill>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

function JoinDecision({req,onSaved}){
 const [form,setForm]=useState({reason:""});const [declining,setDeclining]=useState(false);
 const editor=useCareEditor({name:"barn_join_review",subjectId:req.id,form,setForm,label:"Facility membership decision",onRestore:()=>setDeclining(true),onSuccess:onSaved});
 const approve=async()=>{if(!window.confirm(`Let ${req.requester_name} join this barn as ${label(req.role)}?`))return;if(await editor.execute("approve",{confirmed:true}))toast.success("Membership approved");};
 const decline=async()=>{if(await editor.execute("decline",{reason:form.reason.trim()||null,confirmed:true}))toast.success("Request declined");};
 return <div className="py-3 hairline" data-testid={`barn-join-request-${req.id}`}><CareEditorStatus editor={editor}/><p>{req.requester_name} · {label(req.role)} · {req.requester_email}</p>{req.message&&<p>{req.message}</p>}<p>Asked {fmtDate(req.created_at)}</p>{req.approvable===false?<p className="text-equine-inkMuted text-[12.5px]" data-testid={`barn-join-not-approvable-${req.id}`}>{req.not_approvable_note}</p>:<button type="button" disabled={editor.disabled} onClick={approve} data-testid={`barn-join-approve-${req.id}`}>Approve</button>}<button type="button" onClick={()=>setDeclining(true)} data-testid={`barn-join-decline-${req.id}`}>Decline</button>{declining&&<div><label>Reason (optional)<input disabled={editor.busy || editor.pending || editor.locked} value={form.reason} onChange={e=>setForm({reason:e.target.value})}/></label><button type="button" disabled={editor.disabled} onClick={decline}>Confirm decline</button><button type="button" onClick={()=>editor.guardLeave(()=>setDeclining(false))}>Keep open</button></div>}</div>;
}
