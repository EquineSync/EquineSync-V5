import useWorkspaceEditor from "../../hooks/useWorkspaceEditor";
import CareEditorStatus from "../../components/CareEditorStatus";
/**
 * ConfirmActionModal — generic confirmation/note prompt for any
 * destructive or sensitive admin mutation. Used by Admin-3 for
 * reject / request-info / suspend / reactivate.
 *
 * Read-only palette: Midnight Graphite + Slate Navy + Frost White +
 * Smoky Lilac. The primary action button is Slate Navy on hover-Graphite,
 * cancel is a neutral Frost outline. Optional note field is capped
 * client-side at 500 chars to match the backend.
 */
import React, { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import AdminDialog, { AdminDialogTitle, CLOSE_TARGET } from "./AdminDialog";

const NOTE_MAX = 500;

export default function ConfirmActionModal(props) {return props.open && props.subjectId ? <ActionBody key={`${props.subjectId}:${props.action}`} {...props}/> : null;}
function ActionBody({
  subjectId, action,
  open,
  title,
  description,
  confirmLabel,
  noteLabel,
  noteRequired = false,
  busy = false,
  onCancel,
  onConfirm,
  testId,
}) {
  const [note, setNote] = useState("");
  const noteBox = useRef(null);
  const cancelButton = useRef(null);
  const editor=useWorkspaceEditor({adapter:"admin_user_action_editor",subjectId,recordId:action,form:{note},setForm:v=>setNote(v.note||""),label:"Account action reason",onSuccess:()=>onConfirm()});

  useEffect(() => { if (!open) setNote(""); }, [open]);

  if (!open) return null;

  const noteOver = note.length > NOTE_MAX;
  const canConfirm = !editor.disabled && !busy && (!noteRequired || note.trim().length > 0) && !noteOver;

  return (
    // Opens on the reason box when there is one, otherwise on Cancel: never on the action itself.
    // While the action is being sent, nothing closes the window: not Cancel, the X, Escape or the backdrop.
    <AdminDialog testId={testId || "admin-confirm-modal"} onClose={()=>editor.guardLeave(onCancel)} closeDisabled={busy}
      className="fixed inset-0 z-50 flex items-center justify-center px-4"
      backdropClassName="absolute inset-0 bg-equinesync-graphite/60"
      panelClassName="relative w-full max-w-md bg-equine-surface rounded-xl border border-equinesync-graphite/10 shadow-2xl"
      describedBy={description ? "admin-confirm-description" : undefined}
      initialFocus={() => [noteBox.current, cancelButton.current]}>
        <div className="p-5 border-b border-equinesync-graphite/10 flex items-start justify-between">
          <div>
            <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70">
              Admin action
            </div>
            <AdminDialogTitle className="mt-1 font-display text-xl text-equinesync-graphite font-medium">
              {title}
            </AdminDialogTitle>
          </div>
          <button
            type="button"
            onClick={()=>editor.guardLeave(onCancel)}
            disabled={busy}
            className={`${CLOSE_TARGET} text-equinesync-graphite/70 hover:text-equinesync-graphite disabled:opacity-50`}
            data-testid="admin-confirm-close"
            aria-label="Close"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
        <div className="p-5 space-y-4">
          <CareEditorStatus editor={editor} />
          {description && (
            <p id="admin-confirm-description" className="text-[14px] text-equinesync-graphite/70 leading-relaxed">
              {description}
            </p>
          )}
          {noteLabel && (
            <div>
              <label htmlFor="admin-confirm-note" className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1.5">
                {noteLabel}{noteRequired && <span className="text-equinesync-slate"> *</span>}
              </label>
              <textarea id="admin-confirm-note" ref={noteBox} disabled={editor.disabled || busy}
                value={note}
                onChange={(e) => setNote(e.target.value)}
                rows={3}
                maxLength={NOTE_MAX + 100}
                data-testid="admin-confirm-note"
                className="w-full rounded-lg border border-equinesync-graphite/15 bg-equinesync-frost p-3 text-[14px] text-equinesync-graphite resize-y focus:outline-none focus:border-equinesync-slate"
                placeholder="Reason or context — visible to the user when surfaced."
              />
              <div className="mt-1 text-[14px] tracking-wide text-equinesync-graphite/70 flex justify-between">
                <span>Stored in the audit trail.</span>
                <span className={noteOver ? "text-equinesync-slate" : ""}>
                  {note.length} / {NOTE_MAX}
                </span>
              </div>
            </div>
          )}
        </div>
        <div className="p-5 border-t border-equinesync-graphite/10 flex justify-end gap-2">
          <button
            ref={cancelButton}
            type="button"
            onClick={()=>editor.guardLeave(onCancel)}
            disabled={busy}
            data-testid="admin-confirm-cancel"
            className="px-4 py-2 rounded-lg border border-equinesync-graphite/15 text-[14px] tracking-wide text-equinesync-graphite hover:bg-equinesync-frost disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => editor.execute(action,note.trim() ? {review_note:note.trim()} : {})}
            disabled={!canConfirm}
            data-testid="admin-confirm-submit"
            className="px-4 py-2 rounded-lg bg-equinesync-slate text-equinesync-frost text-[14px] tracking-wide hover:bg-equinesync-graphite disabled:opacity-50"
          >
            {busy ? "Working…" : confirmLabel}
          </button>
        </div>
    </AdminDialog>
  );
}
