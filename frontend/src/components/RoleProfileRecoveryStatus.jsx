import React from "react";
import { RecoveryStatus } from "../context/InputRecoveryContext";

export default function RoleProfileRecoveryStatus({ editor, saving }) {
  return <div className="mb-5 space-y-3" data-testid="role-profile-recovery">
    <RecoveryStatus recovery={editor.recovery} />
    {editor.locked && <p role="status">Sign in again to review your private profile.</p>}
    {editor.saveError && <p role="alert" className="text-sm text-equine-clay">{editor.saveError}</p>}
    {editor.pendingSave ? <div className="space-y-2 text-sm">
      <p>This save needs confirmation. Check its receipt without saving again.</p>
      <button type="button" className="btn-secondary" disabled={saving || editor.locked} onClick={editor.checkSave}>Check profile save</button>
    </div> : !editor.locked && <button type="button" className="btn-secondary" disabled={saving} onClick={editor.reviewCurrent}>Review current saved profile</button>}
    {editor.currentReview && <div className="rounded-lg border border-equine-hairline p-4 text-sm space-y-3" data-testid="profile-current-review">
      <p>Your unfinished edits remain in the form. Review the current saved values before keeping your edits against this version.</p>
      <dl className="space-y-2">{editor.fields.map((field) => <div key={field}>
        <dt className="font-medium capitalize">{field.replace(/_/g, " ")}</dt>
        <dd className="whitespace-pre-wrap break-words">{Array.isArray(editor.currentReview[field]) ? editor.currentReview[field].join(", ") : editor.currentReview[field] || "—"}</dd>
      </div>)}</dl>
      <button type="button" className="btn-secondary" disabled={saving} onClick={editor.keepEdits}>Keep my edits against this version</button>
      <p className="text-xs">This does not save the profile. Use the profile save button when ready.</p>
    </div>}
  </div>;
}
