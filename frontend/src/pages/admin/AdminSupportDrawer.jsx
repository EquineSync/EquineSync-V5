import useWorkspaceEditor from "../../hooks/useWorkspaceEditor";
import CareEditorStatus from "../../components/CareEditorStatus";
/**
 * AdminSupportDrawer — read + the 3 gated mutations.
 *
 * Mutations call the server, which audits each change. Note body
 * stays in the ticket record; server logs only `note_present: true`.
 * billing_admin / read_only_auditor are blocked at the API layer.
 */
import React, { useEffect, useState } from "react";
import { X, History, Mail, MessageSquare, UserPlus } from "lucide-react";
import { api, parseDate } from "../../lib/api";
import { adminReadError } from "../../lib/adminErrorText";
import AuditOutcomePill from "./AuditOutcomePill";
import UserStatusBadge from "./UserStatusBadge";
import useAdminPanelFocus, { focusRecordOpener } from "./useAdminPanelFocus";
import AdminDialog, { AdminDialogTitle, CLOSE_TARGET } from "./AdminDialog";

const STATUSES = ["new", "in_progress", "waiting", "resolved"];

const formatTs = (iso) => {
  if (!iso) return "—";
  try { return parseDate(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" }); }
  catch { return iso; }
};

export default function AdminSupportDrawer(props) { return props.open ? <AdminSupportBody key={props.ticketRef} {...props}/> : null; }
function AdminSupportBody({ ticketRef, open, onClose, onMutated }) {
  const panelTitle = useAdminPanelFocus(ticketRef, { returnFocus: false });
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const [note, setNote] = useState("");
  const [assignee, setAssignee] = useState("");
  const afterSave=()=>{reload();onMutated?.();};
  const editor=useWorkspaceEditor({adapter:"admin_support_editor",subjectId:ticketRef,recordId:"note",form:{note},setForm:v=>setNote(v.note||""),label:"Support ticket note",onLock:()=>setData(null),onSuccess:afterSave,onRejected:()=>reload()});
  const assignment=useWorkspaceEditor({adapter:"admin_support_editor",subjectId:ticketRef,recordId:"assignment",form:{assignee},setForm:v=>setAssignee(v.assignee||""),label:"Support ticket assignment",onSuccess:afterSave,onRejected:()=>reload()});
  const statusEditor=useWorkspaceEditor({adapter:"admin_support_editor",subjectId:ticketRef,recordId:"status",form:{},setForm:()=>{},label:"Support ticket status",onSuccess:afterSave,onRejected:()=>reload()});
  const busy=editor.busy || assignment.busy || statusEditor.busy;
  const held=busy || editor.pending || assignment.pending || statusEditor.pending || editor.locked;
  const {capture,requestConfig}=editor;

  const reload = () => {
    if (!ticketRef) return;
    const current=capture();
    setLoading(true);
    return api.get(`/admin/portal/support/${ticketRef}`,requestConfig)
      .then((r) => { if(current()){setData(r.data); setErr(null);} })
      .catch((e) => {if(current())setErr(adminReadError(e, "Could not load ticket."));})
      .finally(() => {if(current())setLoading(false);});
  };

  useEffect(() => {
    if (!open || !ticketRef) return;
    let cancelled = false;const current=capture();
    api.get(`/admin/portal/support/${ticketRef}`,requestConfig)
      .then((r) => { if (!cancelled && current()) { setData(r.data); setErr(null); } })
      .catch((e) => { if (!cancelled && current()) setErr(adminReadError(e, "Could not load ticket.")); })
      .finally(() => { if (!cancelled && current()) setLoading(false); });
    return () => { cancelled = true; };
  }, [open, ticketRef, capture, requestConfig]);

  const changeStatus = async next => statusEditor.execute("status",{status:next});
  const assign = async () => assignment.execute("assign",{assignee_user_id:assignee.trim() || null});
  const addNote = async () => note.trim() && editor.execute("notes",{body:note});

  if (!open) return null;
  const ticket = editor.locked ? null : data?.ticket;

  return (
    <AdminDialog testId="admin-support-drawer" className="fixed inset-0 z-50 flex" onClose={()=>editor.guardLeave(onClose)}
      backdropClassName="flex-1 bg-equinesync-graphite/40"
      panelAs="aside" panelClassName="w-full max-w-xl bg-equine-surface border-l border-equinesync-graphite/10 overflow-y-auto"
      initialFocus={() => panelTitle.current} returnFocus={() => focusRecordOpener(ticketRef)}>
        <CareEditorStatus editor={editor} /><CareEditorStatus editor={assignment} /><CareEditorStatus editor={statusEditor} />
        <header className="sticky top-0 z-10 bg-equine-surface border-b border-equinesync-graphite/10 px-5 py-4 flex items-start justify-between">
          <div className="min-w-0">
            <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70">
              Support ticket
            </div>
            <AdminDialogTitle asChild>
              <div ref={panelTitle} tabIndex={-1} className="mt-0.5 font-display text-lg text-equinesync-graphite font-medium truncate">
                {ticket?.subject || ticketRef}
              </div>
            </AdminDialogTitle>
          </div>
          <button type="button" onClick={()=>editor.guardLeave(onClose)}
                  className={`${CLOSE_TARGET} text-equinesync-graphite/70 hover:text-equinesync-graphite`}
                  data-testid="admin-support-drawer-close" aria-label="Close">
            <X className="w-4 h-4" />
          </button>
        </header>

        <div className="p-5 space-y-5">
          {loading && (
            <div className="space-y-3" data-testid="admin-support-drawer-loading">
              {[0,1,2].map((i) => <div key={i} className="h-16 bg-equinesync-graphite/5 rounded animate-pulse" />)}
            </div>
          )}
          {err && <div className="text-[14px] text-equinesync-graphite/70" data-testid="admin-support-drawer-error">{err}</div>}

          {ticket && (
            <>
              <section data-testid="admin-support-drawer-summary">
                <div className="flex items-center gap-2 text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">
                  <Mail className="w-3 h-3" />Ticket
                </div>
                <div className="rounded-lg bg-equinesync-frost p-3 text-[14px] text-equinesync-graphite space-y-1">
                  <div><span className="text-equinesync-graphite/70">Reference:</span> <span className="font-mono text-[14px] break-all">{ticketRef}</span></div>
                  <div><span className="text-equinesync-graphite/70">From:</span> {ticket.submitter_email || ticket.submitter_user_id || "—"}</div>
                  <div><span className="text-equinesync-graphite/70">Channel:</span> {ticket.channel || "—"}</div>
                  <div><span className="text-equinesync-graphite/70">Category:</span> {ticket.category || "support"}</div>
                  <div><span className="text-equinesync-graphite/70">Severity:</span> {ticket.severity || "medium"}</div>
                  <div><span className="text-equinesync-graphite/70">Status:</span> <UserStatusBadge value={ticket.status} /></div>
                  <div><span className="text-equinesync-graphite/70">Assignee:</span> {ticket.assignee_email || "Unassigned"}</div>
                  <div><span className="text-equinesync-graphite/70">Updated:</span> {formatTs(ticket.updated_at)}</div>
                </div>
                {ticket.description && (
                  <div className="mt-2 text-[14px] text-equinesync-graphite/80 whitespace-pre-wrap rounded-lg bg-equinesync-frost p-3">
                    {ticket.description}
                  </div>
                )}
              </section>

              <section data-testid="admin-support-drawer-status">
                <div className="text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">Change status</div>
                <div className="flex flex-wrap gap-2">
                  {STATUSES.map((s) => (
                    <button key={s} type="button" disabled={held || statusEditor.disabled || s === ticket.status}
                            onClick={() => changeStatus(s)}
                            data-testid={`admin-support-status-${s}`}
                            className={`px-3 py-1.5 rounded-lg text-[14px] border ${
                              s === ticket.status
                                ? "bg-equinesync-graphite text-equinesync-frost border-equinesync-graphite"
                                : "border-equinesync-graphite/15 text-equinesync-graphite/80 hover:bg-equinesync-frost disabled:opacity-40"
                            }`}>{s}</button>
                  ))}
                </div>
              </section>

              <section data-testid="admin-support-drawer-assign">
                <div className="flex items-center gap-2 text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">
                  <UserPlus className="w-3 h-3" />Assign
                </div>
                <div className="flex gap-2">
                  <input disabled={held || assignment.disabled} type="text" value={assignee}
                         onChange={(e) => setAssignee(e.target.value)}
                         placeholder="Platform admin user id (blank to clear)"
                         data-testid="admin-support-assign-input"
                         className="flex-1 px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px]" />
                  <button type="button" onClick={assign} disabled={held || assignment.disabled}
                          data-testid="admin-support-assign-btn"
                          className="px-3 py-2 rounded-lg bg-equinesync-graphite text-equinesync-frost text-[14px] disabled:opacity-40">
                    {busy ? "…" : "Update"}
                  </button>
                </div>
              </section>

              <section data-testid="admin-support-drawer-notes">
                <div className="flex items-center gap-2 text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">
                  <MessageSquare className="w-3 h-3" />Internal notes
                </div>
                {ticket.internal_notes && ticket.internal_notes.length ? (
                  <ul className="space-y-2 mb-3">
                    {ticket.internal_notes.map((n) => (
                      <li key={n.id} className="rounded-lg bg-equinesync-frost p-3 text-[14px] text-equinesync-graphite/85">
                        <div className="text-equinesync-graphite/70 text-[14px] mb-1">
                          {n.author_email || n.author_user_id} · {formatTs(n.ts)}
                        </div>
                        <div className="whitespace-pre-wrap">{n.body}</div>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <div className="text-[14px] text-equinesync-graphite/70 mb-3">No internal notes yet.</div>
                )}
                <textarea disabled={held || editor.disabled} value={note} onChange={(e) => setNote(e.target.value)}
                          rows={3} placeholder="Add a note (visible to admins only; not logged to audit metadata)…"
                          data-testid="admin-support-note-input"
                          className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px] resize-none" />
                <div className="mt-2 flex justify-end">
                  <button type="button" onClick={addNote} disabled={held || editor.disabled || !note.trim()}
                          data-testid="admin-support-note-submit"
                          className="px-3 py-2 rounded-lg bg-equinesync-graphite text-equinesync-frost text-[14px] disabled:opacity-40">
                    {busy ? "…" : "Add note"}
                  </button>
                </div>
              </section>

              <section data-testid="admin-support-drawer-audit">
                <div className="flex items-center gap-2 text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">
                  <History className="w-3 h-3" />Recent activity
                </div>
                {data?.recent_activity?.length ? (
                  <ul className="space-y-1">
                    {data.recent_activity.map((a, i) => (
                      <li key={a.id || `${a.action}-${i}`} className="text-[14px] text-equinesync-graphite/75">
                        <span className="text-equinesync-graphite font-medium">{a.action}</span> · {formatTs(a.ts)} · {a.actor_email || "—"} <AuditOutcomePill outcome={a.outcome} />
                      </li>
                    ))}
                  </ul>
                ) : (
                  <div className="text-[14px] text-equinesync-graphite/70">No recorded activity yet.</div>
                )}
              </section>
            </>
          )}
        </div>
    </AdminDialog>
  );
}
