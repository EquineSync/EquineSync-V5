import React from "react";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import WithdrawAction from "./WithdrawAction";
export default function CareEditorStatus({ editor }) {
  if (!editor || editor.recovery?.status === "inactive") return null;
  return <div className="my-2 space-y-1 text-[12px]" data-testid="care-editor-recovery">
    <RecoveryStatus recovery={editor.recovery} />
    {(editor.error || editor.sourceError) && <div role="alert">{editor.error || editor.sourceError}</div>}
    {editor.pending && <div className="flex flex-wrap gap-2">
      <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={editor.check}>Check saved action</button>
      <WithdrawAction editor={editor} />
    </div>}
    {editor.noticeRepair && <div className="rounded border p-2"><p>The access change is saved. Complete only its remaining saved inbox notices; this does not repeat the access change or send email or SMS.</p><button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={editor.repairNotices}>Complete saved inbox notices</button></div>}
    {!editor.pending && (editor.sourceError || editor.error) && <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={editor.reviewSource}>Review current saved information</button>}
    {editor.sourceReview && !editor.pending && <div className="rounded border p-3" data-testid="care-source-review">
      <p className="font-semibold">Current saved information</p><p>Your private input remains unchanged. Compare it with these current values before continuing.</p>
      {(editor.sourceReview.review || []).map((record, index) => <div key={index} className="mt-2"><p className="font-semibold capitalize">{record.label}</p><dl>{Object.entries(record.values || {}).map(([key, value]) => <div key={key} className="grid grid-cols-2 gap-2"><dt className="capitalize">{key.replace(/_/g, " ")}</dt><dd className="break-words">{value == null ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value)}</dd></div>)}</dl></div>)}
      {!(editor.sourceReview.review || []).length && <p>No existing record values apply to this new entry.</p>}
      <button type="button" className="btn-secondary mt-2" disabled={editor.busy || editor.locked} onClick={editor.acceptReviewedSource}>Use these reviewed values as the starting version</button>
    </div>}
  </div>;
}
