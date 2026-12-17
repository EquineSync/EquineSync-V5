import React from "react";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import WithdrawAction from "./WithdrawAction";

export default function FinanceRecovery({ editor }) {
  return <div className="my-3">
    <RecoveryStatus recovery={editor.recovery} />
    {editor.error && <p role="alert" className="my-2">{editor.error}</p>}
    {editor.pending && <div className="flex flex-wrap gap-2">
      <button type="button" className="btn-secondary" disabled={editor.busy} onClick={editor.check}>Check saved action</button>
      <WithdrawAction editor={editor} />
    </div>}
    {!editor.pending && editor.error && <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={editor.reviewSource}>Review current saved information</button>}
    {editor.sourceReview && !editor.pending && <div className="border rounded p-3"><p>Compare your retained inputs with the current saved values before continuing.</p>{editor.sourceReview.review.map((record,index)=><div key={index}><p>{record.label}</p><dl>{Object.entries(record.values).map(([key,value])=><div key={key}><dt>{key.replaceAll("_"," ")}</dt><dd>{value == null ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value)}</dd></div>)}</dl></div>)}<button type="button" disabled={editor.busy || editor.locked} onClick={editor.acceptReviewedSource}>Use these reviewed values as the starting version</button></div>}
    {!editor.pending && editor.baseVersion === "loading" && <button type="button" className="btn-secondary" onClick={() => editor.refreshSource(true)}>Retry current source</button>}
  </div>;
}
