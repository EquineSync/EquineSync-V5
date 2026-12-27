import React, { useCallback, useEffect, useRef, useState } from "react";
import * as AlertDialog from "@radix-ui/react-alert-dialog";
import { api, fmtTime, fmtDate, activeBarn } from "../lib/api";
import { Bell, CheckCheck, Inbox, Check, X, MessageSquare } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import useWorkspaceEditor from "../hooks/useWorkspaceEditor";
import {useOperationalContext} from "../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "./onboarding/OperationalRecoveryStatus";
import ArenaDecisionNotice from "./ArenaDecisionNotice";
import { activateBarnContext, eligibleBarnContexts } from "./BarnSwitcher";
import { DECISION_STATES, decisionStateForServiceRequest } from "../lib/trustWorkflow";

const DECIDER_ROLES = ["admin", "barn_manager", "trainer"];

// FF-29-R001: Unread is the read marker; Action Needed is the state of each
// record in its own domain (read or not), so the two never settle each other.
const VIEWS = [
  { id: "all", label: "All", empty: "A quiet inbox. We'll let you know." },
  { id: "unread", label: "Unread", empty: "Nothing unread." },
  { id: "action", label: "Action Needed", empty: "Nothing is waiting on you." },
];

const REQUEST_TYPE_LABEL = {
  extra_ride: "Extra ride",
  trim_request: "Trim request",
  blanket_change: "Blanket change",
  body_clip: "Body clip",
  vet_appt: "Vet appointment",
  farrier_appt: "Farrier appointment",
  hand_walk: "Hand walk",
  schedule_change: "Schedule change",
  arena_use: "Arena use",
  other: "Other request",
};

// The stored title, above the summary (lead, 15 Nov 2026: a "Lesson cancelled" card did not say so). A row written
// without a title stores its event type (notifications._deliver_inbox), which is not words for a reader, so that is
// left out, and so is a title the summary already starts with (most task notices: "Feed" / "Feed marked done"). A
// guardian's copy (guardian_copy_for) keeps its "For <name>" prefix (core/in_app_notices), and is judged on the title after it; a barn
// prefix added for a second barn ("Barn X: ...") does not hide an event-type fallback.
export function noticeTitle(n) {
  const title = typeof n?.title === "string" ? n.title.trim() : "";
  if (!title) return "";
  const prefix = n.guardian_copy_for ? /^(For [^:]+):\s*(.*)$/.exec(title) : null;   // only a guardian's copy has one
  const forWhom = prefix ? prefix[1] : "";
  const base = (prefix ? prefix[2] : title).trim();
  const type = typeof n.event_type === "string" ? n.event_type : "";
  const summary = typeof n.summary === "string" ? n.summary.trim() : "";
  const untitled = !base || (type && (base === type || base.endsWith(`: ${type}`)));
  return untitled || saysTitle(summary, base) ? forWhom : title;
}

// The summary already says the title, as a whole phrase anywhere in it: a broadcast's "<sender>: <subject>" and its
// reply's 'A reply to "<subject>"' (routes/broadcasts.py), or a task's "Feed marked done". "Feeder broken" does not.
function saysTitle(summary, title) {
  if (!summary || !title) return false;
  for (let at = summary.indexOf(title); at !== -1; at = summary.indexOf(title, at + 1)) {
    const before = at === 0 ? "" : summary[at - 1];
    const after = summary[at + title.length] || "";
    if (!/[\p{L}\p{N}]/u.test(before) && !/[\p{L}\p{N}]/u.test(after)) return true;
  }
  return false;
}

/**
 * NotificationsBell — quiet operational awareness, not a command center.
 *
 * Drawer composition:
 *   1. (Admin/Manager/Trainer only) Pending service requests — one-tap
 *      Approve + inline "Decline with a note" expansion. Saves owners
 *      4-12 hours of admin latency by removing the navigate-to-portal hop
 *      surfaced in OPERATIONAL_SIMULATION §5.3.
 *   2. Inbox — task-event notifications (existing behaviour, untouched).
 *
 * Tone constraints (Batch C, per founder direction):
 *   - Approve / Decline label only; no punitive denial wording.
 *   - Decline expands inline; no separate modal.
 *   - Decline reason is optional; submitting without a note still works.
 *   - Success toast: "Approved." or "Declined with a note." — never punitive.
 */
export default function NotificationsBell() {const {user}=useAuth();return <NotificationsWorkspace key={JSON.stringify([user?.id,activeBarn.get(),user?.barn_id,user?.role])}/>;}
function NotificationsWorkspace() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const canDecide = DECIDER_ROLES.includes(user?.role);
  const notificationLink = (n) => {
    // Older stored billing notices already identify their invoice. Resolve
    // that opaque id only against the recipient's current authorized list.
    const legacyInvoice = ["/my-bills", "/owner-portal"].includes(n.link) &&
      n.event_type === "barn_invoice.sent" && typeof n.event_id === "string" && n.event_id;
    const facility = n.barn_id || n.facility_id || activeBarn.get() || user?.barn_id;
    return legacyInvoice
      ? `/my-bills?invoice_id=${encodeURIComponent(n.event_id)}${facility ? `&facility_id=${encodeURIComponent(facility)}` : ""}` : n.link;
  };
  // Row activation and the real link share the same target, including when
  // the user opens the link from the keyboard or in another tab.
  // A notice from a barn the reader isn't working in opens that barn, when they belong to it.
  const otherBarn = (n) => n.barn_id && n.barn_id !== (activeBarn.get() || user?.barn_id) &&
    eligibleBarnContexts(user).some((barn) => barn.barn_id === n.barn_id);
  // FF-01-R005 (Shell SHELL-REQ-003): a different barn is never entered from a click alone. The reader is asked,
  // naming both barns; staying leaves everything as it was, with the notice unread (lead ruling, 22 Nov 2026).
  const [switchAsk, setSwitchAsk] = useState(null);
  const barnName = (barnId) => eligibleBarnContexts(user).find((barn) => barn.barn_id === barnId)?.name || null;
  const openInItsBarn = (n, link) => {
    setOpen(false);
    setSwitchAsk({ notice: n, link });
  };
  const confirmSwitch = async () => {
    const ask = switchAsk;
    setSwitchAsk(null);
    if (!ask) return;
    // Switching reloads the page, which would cancel the read; a slow one doesn't hold the reader up.
    await Promise.race([markOne(ask.notice.id), new Promise((resolve) => setTimeout(resolve, 1500))]);
    try { await activateBarnContext(ask.notice.barn_id, ask.link); }
    catch { toast.error("Your unfinished work needs attention before switching workspaces."); }
  };
  const openNotification = (n) => {
    const link = notificationLink(n);
    if (link && otherBarn(n)) { openInItsBarn(n, link); return; }
    markOne(n.id);
    if (link) { setOpen(false); navigate(link); }
  };

  const [open, setOpen] = useState(false);
  const [view, setView] = useState("all");
  // Closed, the bell only needs its count: the cheap All view. Each response
  // carries the view it was asked for and is applied only while that is still
  // the view to show, so a slow reply never lands under another tab.
  const fetchView = open ? view : "all";
  const fetchViewRef = useRef(fetchView);
  fetchViewRef.current = fetchView;
  const [data, setData] = useState({ items: [], unread: 0 });
  const [pending, setPending] = useState([]);
  // declineFor: id of the request whose inline reason composer is expanded.
  const [declineFor, setDeclineFor] = useState(null);
  const [declineReason, setDeclineReason] = useState("");
  const [declineVisible,setDeclineVisible]=useState(true);
  const scope=useOperationalContext(()=>{setData({items:[],unread:0});setPending([]);setOpen(false);setDeclineFor(null);setDeclineReason("");});
  const {capture,requestConfig}=scope;
  const ref = useRef(null);
  const bellRef = useRef(null);

  const refresh = useCallback(() => {
    const current=capture();
    const asked = fetchView;
    api.get(`/notifications?limit=25&view=${asked}`,requestConfig)
      .then((r) => {if(current() && asked === fetchViewRef.current)setData({ ...r.data, view: asked });})
      .catch(() => {});
    if (canDecide) {
      api.get("/service-requests",requestConfig)
        .then((r) => {if(current())setPending((r.data || []).filter(s=>s.status==="pending"));})
        .catch(() => {});
    } else {
      setPending([]);
    }
  }, [canDecide,capture,requestConfig,fetchView]);

  const [arenaDecision, setArenaDecision] = useState(null);
  const editor=useWorkspaceEditor({adapter:"service_decision_notice",enabled:canDecide,form:{target_id:declineFor||"",reason:declineReason},setForm:value=>{setDeclineFor(value.target_id||null);setDeclineReason(value.reason||"");},emptyForm:{target_id:"",reason:""},label:"Service request decision",onRestore:()=>setDeclineVisible(true),onSuccess:(result, action)=>{setArenaDecision(result?.notice_operation_id ? {result, action} : null);return refresh();}});
  const guardLeave=editor.guardLeave;
  // FF-39-R001: the decision editor runs for every decider, so its recovery line shows only when it says something about
  // their own decision: the decline form open, an action held, a lock, an error, or a draft saved or restored. With
  // nothing typed it showed "Preparing private recovery…", then "Private recovery ready", above every notice.
  const recovery=editor.recovery;
  const recoveryToSay=Boolean((declineVisible&&declineFor)||editor.pending||editor.locked||editor.error
    ||(recovery&&(recovery.restored||recovery.error||recovery.retainedCopies||recovery.conflicts
      ||!["preparing","ready","inactive"].includes(recovery.status))));
  useEffect(() => {
    refresh();
    const id = setInterval(refresh, 30_000);
    return () => clearInterval(id);
  }, [refresh]);

  // Close on outside click.
  useEffect(() => {
    if (!open) return undefined;
    const onClick = (e) => {
      if (ref.current && !ref.current.contains(e.target)) {
        guardLeave(()=>setOpen(false));
      }
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, [open,guardLeave]);

  // FF-29-R001: mark only what this page displayed. Other pages and anything
  // that arrived after the list was fetched stay unread.
  // Only the list fetched for the view on screen is ever shown or marked.
  const listLoading = data.view !== view;
  const listed = listLoading ? [] : data.items;
  const shownUnreadIds = listed.filter((n) => !n.read_at).map((n) => n.id);
  const [readAnnouncement, setReadAnnouncement] = useState("");
  const [markingShown, setMarkingShown] = useState(false);
  const statusRef = useRef(null);
  const markShownRef = useRef(null);
  const markingRef = useRef(false);
  const refocusMarkShown = useRef(false);
  // After a failed attempt the re-enabled button gets focus back for a retry.
  useEffect(() => {
    if (!markingShown && refocusMarkShown.current) { refocusMarkShown.current = false; markShownRef.current?.focus(); }
  }, [markingShown]);
  // A repeated message is cleared first so the live region announces it again.
  const announce = (text) => { setReadAnnouncement(""); setTimeout(() => setReadAnnouncement(text), 50); };
  const markShown = async () => {
    if (markingRef.current || shownUnreadIds.length === 0) return;
    markingRef.current = true;
    setMarkingShown(true);
    // The button disappears once nothing shown is unread; keep keyboard focus in the panel.
    statusRef.current?.focus();
    try {
      await api.post("/notifications/read-displayed",{ids:shownUnreadIds},requestConfig);
      announce(shownUnreadIds.length === 1 ? "The notification shown is marked read." : "The notifications shown are marked read.");
      refresh();
    } catch (err) {
      announce("Could not mark these notifications as read.");
      console.warn("[notifications] mark-shown failed", err);
      refocusMarkShown.current = true;
    } finally {
      markingRef.current = false;
      setMarkingShown(false);
    }
  };

  const markOne = async (id) => {
    try {
      await api.post(`/notifications/${id}/read`,{},requestConfig);
      refresh();
    } catch (err) {
      console.warn("[notifications] mark-one failed", err);
    }
  };

  const approve=async id=>{const result=await editor.execute("approve",{target_id:id,reason:""});if(result)toast.success(result.data.status==="reservation_review_required"?"Arena availability changed. Review the pending request again.":"Approved.");};
  const openDecline=id=>{if(editor.disabled)return;setDeclineFor(id);setDeclineReason("");setDeclineVisible(true);};
  const cancelDecline=()=>guardLeave(()=>setDeclineVisible(false));
  const submitDecline=async()=>{if(declineFor&&await editor.execute("decline",{target_id:declineFor,reason:declineReason.trim()}))toast.success("Declined with a note.");};

  const totalUnread = data.unread + pending.length;

  return (
    <div className="relative" ref={ref}>
      <button
        ref={bellRef}
        data-testid="notifications-btn"
        onClick={() => open?guardLeave(()=>setOpen(false)):(setReadAnnouncement(""),setOpen(true))}
        aria-label="Notifications"
        className="p-2 rounded-lg hover:bg-equine-soft relative transition-colors tap-44"
      >
        <Bell strokeWidth={1.5} className="w-[18px] h-[18px]" />
        {totalUnread > 0 && (
          <span
            data-testid="notifications-unread-dot"
            className="absolute top-0 right-0 min-w-[20px] h-[20px] px-1 rounded-full bg-equine-clay text-white text-[12px] font-semibold flex items-center justify-center"
          >
            {totalUnread > 9 ? "9+" : totalUnread}
          </span>
        )}
      </button>

      {open && (
        <div
          data-testid="notifications-panel"
          className="absolute right-0 mt-2 w-[380px] max-w-[92vw] bg-equine-card border border-equine-hairline rounded-2xl shadow-2xl z-50 overflow-hidden"
        >
          <div className="flex items-center justify-between px-4 py-3 border-b border-equine-hairline">
            <div className="flex items-center gap-2">
              <Inbox className="w-3.5 h-3.5 text-equine-inkMuted" />
              <span className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted font-semibold">
                Inbox
              </span>
            </div>
            <div className="flex items-center gap-2">
              {shownUnreadIds.length > 0 && (
                <button
                  data-testid="notifications-mark-shown"
                  ref={markShownRef}
                  onClick={markShown}
                  disabled={markingShown}
                  className="text-sm text-equine-navy hover:underline inline-flex items-center gap-1"
                >
                  <CheckCheck className="w-3 h-3" /> Mark These Read
                </button>
              )}
              <span className="sr-only" role="status" aria-live="polite" tabIndex={-1} ref={statusRef} data-testid="notifications-read-status">{readAnnouncement}</span>
            </div>
          </div>
          {arenaDecision && <ArenaDecisionNotice key={arenaDecision.result.notice_operation_id + arenaDecision.action} adapter="service_decision_notice" {...arenaDecision} />}
          <div role="group" aria-label="Show notifications" className="flex gap-1 px-3 py-2 border-b border-equine-hairline">
            {VIEWS.map((v) => (
              <button key={v.id} type="button" aria-pressed={view === v.id} data-testid={`notifications-view-${v.id}`}
                onClick={() => setView(v.id)}
                className={`min-h-[32px] px-2.5 rounded-full text-sm ${view === v.id ? "bg-equine-soft text-equine-ink font-semibold" : "text-equine-inkMuted hover:text-equine-ink"}`}>
                {v.label}
              </button>
            ))}
          </div>

          <div className="max-h-[480px] overflow-y-auto scrollbar-luxe">
            {canDecide&&<>{recoveryToSay&&<OperationalRecoveryStatus editor={editor}/>}{editor.sourceError&&<p role="alert">{editor.sourceError}</p>}</>}{/* Pending service requests — admin / manager / trainer only */}
            {canDecide && view !== "unread" && pending.length > 0 && (
              <div
                data-testid="pending-requests-section"
                className="border-b border-equine-hairline"
              >
                <div className="px-4 pt-3 pb-2 flex items-center gap-2">
                  <MessageSquare className="w-3.5 h-3.5 text-equine-lavender" />
                  <span className="text-sm uppercase tracking-[0.06em] text-equine-ink font-semibold">
                    Pending Requests
                  </span>
                  <span className="text-sm text-equine-inkMuted">{pending.length}</span>
                </div>
                {pending.map((sr) => {
                  const isExpanded = declineVisible && declineFor === sr.id;
                  const isBusy = editor.disabled;
                  const decisionKey = decisionStateForServiceRequest(sr);
                  const decision = DECISION_STATES[decisionKey];
                  return (
                    <div
                      key={sr.id}
                      data-testid={`pending-request-${sr.id}`}
                      className="px-4 py-3 hairline"
                    >
                      <div className="text-sm text-equine-ink leading-snug">
                        <span className="font-semibold">
                          {REQUEST_TYPE_LABEL[sr.type] || sr.type.replace("_", " ")}
                        </span>
                        {sr.horse_name && ` · ${sr.horse_name}`}
                      </div>
                      {sr.details && (
                        <div className="text-sm text-equine-inkMuted mt-1 leading-relaxed">
                          {sr.details}
                        </div>
                      )}
                      {sr.type === "arena_use" && (
                        <div className="text-sm text-equine-inkMuted mt-1 leading-relaxed">
                          {sr.arena_name || "Arena"} · {sr.requested_date || "Date TBD"} {sr.requested_time || ""} · {(sr.rental_duration || "duration").replace(/_/g, " ")}
                        </div>
                      )}
                      <div className="text-sm text-equine-inkMuted mt-1">
                        {sr.requester_name} · {fmtDate(sr.created_at)}
                      </div>
                      <div
                        className="mt-2 rounded-md border border-equine-hairline bg-equine-soft/60 px-2.5 py-2"
                        data-testid={`pending-decision-state-${sr.id}`}
                      >
                        <div className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted font-semibold">
                          Decision State · {decision.label}
                        </div>
                        <div className="text-sm text-equine-inkMuted mt-1 leading-relaxed">
                          {decision.meaning}
                        </div>
                      </div>

                      {!isExpanded ? (
                        <div className="mt-2.5 flex items-center gap-2">
                          <button
                            data-testid={`pending-approve-${sr.id}`}
                            onClick={() => approve(sr.id)}
                            disabled={isBusy}
                            className="inline-flex items-center gap-1 text-sm px-3 py-1.5 rounded-full bg-equine-action text-equine-onAction hover:bg-equine-actionHover tap-44 disabled:opacity-50"
                          >
                            <Check className="w-3 h-3" strokeWidth={2.2} /> Approve
                          </button>
                          <button
                            data-testid={`pending-decline-open-${sr.id}`}
                            onClick={() => openDecline(sr.id)}
                            disabled={isBusy}
                            className="inline-flex items-center gap-1 text-sm px-3 py-1.5 rounded-full border border-equine-hairline text-equine-inkMuted hover:text-equine-ink hover:border-equine-graphite tap-44 disabled:opacity-50"
                          >
                            <X className="w-3 h-3" strokeWidth={2.2} /> Decline
                          </button>
                        </div>
                      ) : (
                        <div className="mt-2.5 space-y-2" data-testid={`pending-decline-composer-${sr.id}`}>
                          <textarea
                            value={declineReason}
                            disabled={editor.disabled}
                            onChange={(e) => setDeclineReason(e.target.value)}
                            placeholder="Optional note for the owner (e.g. 'farrier already booked Thursday')"
                            data-testid={`pending-decline-reason-${sr.id}`}
                            rows={2}
                            className="w-full bg-equine-soft border border-equine-graphite/50 rounded-md px-2.5 py-2 text-sm text-equine-ink placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none resize-y"
                          />
                          <div className="flex items-center justify-end gap-2">
                            <button
                              data-testid={`pending-decline-cancel-${sr.id}`}
                              onClick={cancelDecline}
                              disabled={isBusy}
                              className="text-sm px-3 py-1.5 text-equine-inkMuted hover:text-equine-ink tap-44 disabled:opacity-50"
                            >
                              Cancel
                            </button>
                            <button
                              data-testid={`pending-decline-submit-${sr.id}`}
                              onClick={submitDecline}
                              disabled={isBusy}
                              className="text-sm px-3 py-1.5 rounded-full bg-equine-action text-equine-onAction hover:bg-equine-actionHover tap-44 disabled:opacity-50"
                            >
                              {isBusy ? "Sending…" : "Send"}
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            {/* Inbox — task-event notifications */}
            {listLoading ? (
              <div className="py-10 text-center text-sm text-equine-inkMuted" data-testid="notifications-loading">Loading…</div>
            ) : listed.length === 0 && (!canDecide || view === "unread" || pending.length === 0) ? (
              <div className="py-10 text-center text-sm text-equine-inkMuted" data-testid="notifications-empty">
                {VIEWS.find((v) => v.id === view).empty}
              </div>
            ) : (
              listed.map((n) => (
                <button
                  key={n.id}
                  onClick={() => openNotification(n)}
                  data-testid={`notification-${n.id}`}
                  className={`w-full text-left px-4 py-3 hairline hover:bg-equine-soft/60 transition-colors ${
                    !n.read_at ? "bg-equine-lilac/5" : ""
                  }`}
                >
                  <div className="flex items-start gap-2">
                    {!n.read_at && (
                      <span className="mt-1.5 w-1.5 h-1.5 rounded-full bg-equine-lavender flex-shrink-0" aria-hidden="true" />
                    )}
                    {!n.read_at && <span className="sr-only">Unread: </span>}
                    <div className="flex-1 min-w-0">
                      {noticeTitle(n) && (
                        <div className="text-sm text-equine-ink font-semibold leading-snug break-words line-clamp-2"
                          data-testid={`notification-title-${n.id}`}>{noticeTitle(n)}</div>
                      )}
                      <div className="text-sm text-equine-ink leading-snug">{n.summary}</div>
                      {n.action_needed && (
                        <span className="inline-block mt-1 text-sm uppercase tracking-[0.06em] text-equine-ink font-semibold"
                          data-testid={`notification-action-${n.id}`}>Needs action</span>
                      )}
                      <div className="text-sm text-equine-inkMuted mt-1">
                        {fmtDate(n.occurred_at)} · {fmtTime(n.occurred_at)}
                      </div>
                      {n.link && (
                        <Link
                          to={notificationLink(n)}
                          onClick={(e) => {
                            e.stopPropagation();
                            if (otherBarn(n)) {
                              // A new tab or window (a modified click) stays the reader's choice, but it opens in the
                              // barn they are working in, so the notice stays unread.
                              if (e.metaKey || e.ctrlKey || e.shiftKey) return;
                              e.preventDefault(); openInItsBarn(n, notificationLink(n)); return;
                            }
                            markOne(n.id); setOpen(false);
                          }}
                          className="inline-block mt-1.5 text-sm text-equine-ink underline"
                          data-testid={`notification-link-${n.id}`}
                        >
                          {n.link_label || "Open"}
                        </Link>
                      )}
                    </div>
                  </div>
                </button>
              ))
            )}
          </div>

          <div className="px-4 py-2.5 border-t border-equine-hairline text-right">
            <Link
              to="/settings"
              onClick={() => setOpen(false)}
              className="text-sm text-equine-inkMuted hover:text-equine-navy"
            >
              Notification preferences →
            </Link>
          </div>
        </div>
      )}
      <SwitchBarnAsk ask={switchAsk} targetName={switchAsk ? barnName(switchAsk.notice.barn_id) : null}
        currentName={barnName(activeBarn.get() || user?.barn_id) || (activeBarn.get() ? null : user?.barn_name) || null}
        onStay={() => setSwitchAsk(null)} onSwitch={confirmSwitch} returnFocusTo={bellRef} />
    </div>
  );
}

function SwitchBarnAsk({ ask, targetName, currentName, onStay, onSwitch, returnFocusTo }) {
  const current = currentName || "your current barn";
  const stayLabel = currentName ? `Stay in ${currentName}` : "Stay Here";
  return (
    <AlertDialog.Root open={Boolean(ask)} onOpenChange={(next) => { if (!next) onStay(); }}>
      <AlertDialog.Portal>
        <AlertDialog.Overlay className="fixed inset-0 z-[110] bg-black/60" />
        {/* The notice list has closed, so focus goes back to the bell that opened it, not the top of the page. */}
        <AlertDialog.Content data-testid="notification-switch-ask"
          onCloseAutoFocus={(event) => { event.preventDefault(); returnFocusTo?.current?.focus(); }}
          className="fixed left-1/2 top-1/2 z-[111] w-[calc(100vw-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 rounded-xl bg-equine-surface p-5 text-equine-ink shadow-xl">
          <AlertDialog.Title className="text-lg font-semibold">
            {targetName ? `Switch to ${targetName}?` : "Switch barns to open this notice?"}
          </AlertDialog.Title>
          <AlertDialog.Description className="mt-2 text-sm text-equine-inkMuted">
            You&apos;re working in {current}. This notice is about {targetName || "another barn you belong to"}, so it opens there.
          </AlertDialog.Description>
          <div className="mt-4 flex flex-wrap justify-end gap-2">
            <AlertDialog.Cancel asChild>
              <button type="button" className="btn-secondary tap-44">{stayLabel}</button>
            </AlertDialog.Cancel>
            <AlertDialog.Action asChild>
              <button type="button" className="btn-primary tap-44" onClick={onSwitch}>
                {targetName ? `Switch to ${targetName}` : "Switch Barns"}
              </button>
            </AlertDialog.Action>
          </div>
        </AlertDialog.Content>
      </AlertDialog.Portal>
    </AlertDialog.Root>
  );
}
