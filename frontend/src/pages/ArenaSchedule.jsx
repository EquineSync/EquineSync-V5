import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, CalendarDays, CheckCircle2, Copy, Plus, RefreshCw, Share2 } from "lucide-react";
import { toast } from "sonner";
import { Link } from "react-router-dom";
import useOperationalRecovery from "../hooks/useOperationalRecovery";
import OperationalRecoveryStatus from "../components/onboarding/OperationalRecoveryStatus";
import useWorkspaceEditor from "../hooks/useWorkspaceEditor";
import CareEditorStatus from "../components/CareEditorStatus";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { ADMIN_ROLES } from "../lib/permissions";
import { Card, Empty, PageHeader, StatusPill } from "../components/Primitives";
import QuickAddSheet from "../components/QuickAddSheet";
import ArenaResourcesCard from "../components/ArenaResourcesCard";
// The server's reason when it is words; a structured detail is read for its message, never rendered whole.
const loadErrorText = (err) => { const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : typeof detail?.message === "string" ? detail.message : ""; };

const STATUSES = ["open", "requested", "reserved", "lesson", "maintenance", "private"];
const STATUS_TONE = {
  open: "success",
  requested: "warning",
  reserved: "info",
  lesson: "saddle",
  maintenance: "critical",
  private: "neutral",
};

const DURATION_LABEL = {
  "": "Flexible",
  "30_min": "30 min",
  "1_hour": "1 hour",
  half_day: "Half day",
  full_day: "Full day",
};

const ADD_FIELDS = [
  { key: "arena_name", label: "Arena", required: true, placeholder: "Arena name" },
  { key: "title", label: "Title", required: true, placeholder: "Open ride, lesson block, rental", full: true },
  { key: "date", label: "Date", type: "date", required: true },
  { key: "start_time", label: "Start", placeholder: "HH:MM" },
  { key: "end_time", label: "End", placeholder: "HH:MM" },
  { key: "rental_duration", label: "Duration", kind: "select", opts: ["30_min", "1_hour", "half_day", "full_day"] },
  { key: "status", label: "Status", kind: "select", opts: STATUSES },
  { key: "visibility", label: "Visibility", kind: "select", opts: ["shared_with_owners", "staff_only"] },
  { key: "horse_name", label: "Horse", placeholder: "Horse name" },
  { key: "owner_name", label: "Owner", placeholder: "Owner name" },
  { key: "notes", label: "Notes", kind: "textarea", rows: 3, full: true },
];

// FF-19-R007 (arena_resources): on the night the clocks go back, a time in
// the repeated hour needs to say which one.
const FOLD_OPTS = [{ v: "earlier", l: "Earlier (before clocks go back)" }, { v: "later", l: "Later (after clocks go back)" }];
const FOLD_FIELDS = [
  { key: "start_fold", label: "Start, if the hour repeats", kind: "select", opts: FOLD_OPTS },
  { key: "end_fold", label: "End, if the hour repeats", kind: "select", opts: FOLD_OPTS },
];

// FF-19-R005 (arena_requests): a booking can say which lesson it's for. The server takes any current lesson; the list
// offers the ones still to come, soonest first.
export const lessonOptions = (rows, now = new Date()) => (Array.isArray(rows) ? rows : [])
  .filter((row) => row?.id && !row.cancelled && !["cancelled", "canceled"].includes(String(row.status || "").toLowerCase()))
  .filter((row) => new Date(row.start_time) >= now)
  .sort((a, b) => new Date(a.start_time) - new Date(b.start_time))
  .slice(0, 100)
  .map((row) => ({ v: row.id, l: `${new Date(row.start_time).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}${row.rider_name ? ` · ${row.rider_name}` : ""}${row.horse_name ? ` · ${row.horse_name}` : ""}` }));

// A block left at "open" is free time and holds nothing, so a lesson on it would change nothing families see.
export const blockData = (form) => (form.lesson_id && form.status === "open" ? { ...form, status: "lesson" } : form);

// Roles that can open the Lessons page (App.js trainingWorkflow).
const LESSON_ROLES = ["admin", "barn_owner", "barn_manager", "trainer"];

const labelFor = (value) => String(value || "").replace(/_/g, " ");
const timeKey = (row) => `${row.date || "9999"} ${row.start_time || "99:99"} ${row.arena_name || ""}`;

function MoveLessonBooking({ row, disabled, execute }) {
  const [destination, setDestination] = useState(null);
  const name = (destination || "").trim().replace(/\s+/g, " ");
  const unchanged = name.toLowerCase() === String(row.arena_name || "").trim().replace(/\s+/g, " ").toLowerCase();
  if (destination === null) return (
    <button type="button" className="btn-secondary text-[12px] py-2 px-4" disabled={disabled}
      onClick={() => setDestination("")}>Move to another arena</button>
  );
  const move = async (event) => {
    event.preventDefault();
    if (disabled || !name || unchanged) return;
    const saved = await execute("update", { target_id: row.id, data: { arena_name: name } });
    if (saved) {
      setDestination(null);
      toast.success("Booking moved to " + name);
    }
  };
  return (
    <form onSubmit={move} className="flex flex-wrap items-center gap-2">
      <label className="text-[12px]">Destination arena
        <input autoFocus required value={destination} list="arena-destinations" onChange={event => setDestination(event.target.value)}
          className="ml-2 rounded-lg bg-equine-soft border border-equine-graphite/60 px-2 py-2" />
      </label>
      <button type="submit" className="btn-primary text-[12px] py-2 px-4" disabled={disabled || !name || unchanged}>Move booking</button>
      <button type="button" className="btn-secondary text-[12px] py-2 px-4" disabled={disabled} onClick={() => setDestination(null)}>Cancel</button>
    </form>
  );
}

export default function ArenaSchedule() {
  const { user } = useAuth();
  const canManage = ADMIN_ROLES.includes(user?.role);
  const canPublish = ADMIN_ROLES.includes(user?.role);
  const [board, setBoard] = useState(null);
  const [records, setRecords] = useState([]);
  // True only once the newest board read succeeded. A failed refresh keeps the older board on screen (its title in
  // the header), so sharing it is off and the header says it is not current until a read succeeds again.
  const [boardCurrent, setBoardCurrent] = useState(false);  // gates Publish and Pause; the owner note stays editable, since only Publish shares it
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [addOpen, setAddOpen] = useState(false);
  const [lessons, setLessons] = useState([]);
  const [linking, setLinking] = useState(null);  // { id, lesson_id, was }: the block whose lesson is being changed
  const [actionForm,setActionForm] = useState({target_id:"",data:{}});
  // A released action, accepted reviewed values and a restored draft with nothing held each read the version, then
  // the rows, again. Only the newest load sets the rows, and only the newest version read sets the base
  // (useWorkspaceEditor), so an older answer arriving last can't undo a newer one. A completed action reads
  // the version before this load too (useWorkspaceEditor), so the base is never newer than the rows shown.
  const loadRef = useRef(null);
  const loadSeq = useRef(0);
  const actionEditor = useWorkspaceEditor({adapter:"workspace_module",subjectId:"arena-schedule",onRejected:()=>loadRef.current?.(),onReviewAccepted:()=>loadRef.current?.(),onRestore:(saved)=>saved?.pendingCreate?undefined:loadRef.current?.(),form:actionForm,setForm:setActionForm,emptyForm:{target_id:"",data:{}},label:"Record action",enabled:canManage,onSuccess:async()=>{await load();}});
  const savingId = actionEditor.busy ? "pending" : null;
  const actionRef = useRef(actionEditor); actionRef.current = actionEditor;
  // The status line sits above the board, out of view from a row further down, so the reason comes to the person too.
  useEffect(() => { if (actionEditor.error) toast.error(actionEditor.error); }, [actionEditor.error]);

  const [note, setNote] = useState("");
  const [baseVersion, setBaseVersion] = useState("");
  const editor = useOperationalRecovery({adapter:"onboarding_operations",subjectId:"arena-share",action:"arena-share",form:{note,title:board?.share?.title || "Arena Schedule"},setForm:value=>setNote(value.note || ""),emptyForm:{note:"",title:"Arena Schedule"},baseVersion,setBaseVersion,enabled:canPublish && Boolean(baseVersion) && Boolean(board),label:"Arena Schedule sharing note",
    onLock:()=>{setBoard(null);setNote("");},onSuccess:async result=>{setBaseVersion(result.source_version || "");toast.success("Sharing settings saved");await load();} });
  const sharing = editor.busy;
  const editorRef=useRef(editor);editorRef.current=editor;
  const {capture,requestConfig}=editor;


  useEffect(() => {
    if ((!addOpen && !linking) || !board?.lesson_links || !LESSON_ROLES.includes(user?.role)) return undefined;
    const current = capture();
    api.get("/lessons", requestConfig).then(({ data }) => { if (current()) setLessons(lessonOptions(data)); })
      .catch(() => { if (current()) setLessons([]); });  // the field is optional: the block can still be added
    return undefined;
  }, [addOpen, Boolean(linking), board?.lesson_links, capture, requestConfig, user?.role]);  // eslint-disable-line react-hooks/exhaustive-deps

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    const seq = ++loadSeq.current;
    const page = capture();
    const current = () => page() && seq === loadSeq.current;
    setBoardCurrent(false);
    try {
      // Row actions are checked against the version of the list shown: a block added elsewhere on this page must
      // not leave them refused as "the module changed" (found on staging, 31 Oct). The version is read before the
      // list, so a change between the two reads is refused, never overwritten.
      if (canManage) await actionRef.current.refreshSource?.();
      const [shareRes, moduleRes] = await Promise.all([
        api.get("/arena-schedule-share", requestConfig),
        canManage
          ? api.get("/feature-modules/arena-schedule", requestConfig)
          : Promise.resolve({ data: { records: [] } }),
      ]);
      if (!current()) return;
      setBoard(shareRes.data);
      setBoardCurrent(true);
      setRecords(canManage ? (moduleRes.data.records || []) : (shareRes.data.blocks || []).map((row) => ({ id: row.id, data: row })));
    } catch (err) {
      if (current()) setError(loadErrorText(err) || "Arena schedule is not available.");
    } finally {
      if (current()) setLoading(false);
    }
  }, [canManage, capture, requestConfig]);

  loadRef.current = load;
  useEffect(() => { load(); }, [load]);
  // Load the current source before recovery starts (it is enabled only once baseVersion and the board are
  // here), so the loaded note and title are its baseline, not an unsaved edit. A retained draft is restored
  // over them when recovery starts.
  useEffect(() => {
    if (!canPublish || baseVersion) return;
    const active=editorRef.current,current=active.capture();
    api.get("/onboarding/sources/arena-share",active.requestConfig).then(r=>{if(current()){setNote(r.data.data?.note || "");setBaseVersion(r.data.source_version);}}).catch(()=>{if(current())active.setError("The current sharing source is unavailable. Refresh the page to load it before editing or publishing.");});
  },[canPublish,baseVersion]);


  const rows = useMemo(() => {
    const source = canManage ? records.map((record) => ({ id: record.id, ...(record.data || {}) })) : (board?.blocks || []);
    return [...source].sort((a, b) => timeKey(a).localeCompare(timeKey(b)));
  }, [board, canManage, records]);

  const stats = useMemo(() => ({
    blocks: rows.length,
    open: rows.filter((row) => row.status === "open").length,
    reserved: rows.filter((row) => row.status === "reserved").length,
    maintenance: rows.filter((row) => row.status === "maintenance").length,
  }), [rows]);

  // Read after the await, so a second response cannot overwrite a note typed since; one review at a time.
  const baseVersionRef=useRef(baseVersion);baseVersionRef.current=baseVersion;
  const reviewing=useRef(false);
  const reviewSource = async () => {
    if(reviewing.current)return;
    reviewing.current=true;
    const current=editor.capture();
    try {
      const r=await api.get("/onboarding/sources/arena-share",editor.requestConfig);
      // With no source loaded yet there is no note to keep: load it with its version, never publish over it blank.
      if(current()){if(!baseVersionRef.current)setNote(r.data.data?.note || "");setBaseVersion(r.data.source_version);editor.setError("");await load();}
    } catch {if(current())editor.setError("The current source is unavailable. Your note is retained.");}
    finally {reviewing.current=false;}
  };

  const publish = async enabled => {
    if (!baseVersion || editor.disabled || !boardCurrent) return;
    await editor.submit({enabled,title:board?.share?.title || "Arena Schedule",note},baseVersion);
  };

  const copyLink = async () => {
    const path = board?.share?.share_path || "/arena-schedule";
    try {
      await navigator.clipboard.writeText(`${window.location.origin}${path}`);
      toast.success("Arena schedule link copied");
    } catch {
      toast.error("Could not copy link");
    }
  };

  // The editor shows its own refusal and returns nothing. With an action held it would replay that one, so the row's
  // buttons stay off until it settles, or the page would report this click as done.
  const rowActionsOff = savingId !== null || actionEditor.disabled;
  const setStatus = async (row, status) => {
    if (!canManage || rowActionsOff) return;
    const response = await actionEditor.execute("update",{target_id:row.id,data:{status}});
    if(!response)return;
    toast.success("Arena block updated");
    load();
  };

  const saveLesson = async (row) => {
    if (!canManage || !linking) return;
    // The editor shows its own refusal and returns nothing, so the choice stays open to try again. A block with no status
    // sends none: it holds its time as it is, and an owner would otherwise read it as open.
    const data = blockData({ lesson_id: linking.lesson_id, ...(row.status ? { status: row.status } : {}) });
    const response = await actionEditor.execute("update", { target_id: row.id, data });
    if (!response) return;
    toast.success(linking.lesson_id ? "Lesson linked" : "Lesson removed");
    setLinking(null);
    load();
  };

  const archiveRecord = async (row) => {
    if (rowActionsOff) return;
    const response = await actionEditor.execute("archive",{target_id:row.id,data:{}});
    if(!response)return;
    toast.success("Archived");
    load();
  };

  return (
    <div data-testid="arena-schedule-page">
      {canManage && <CareEditorStatus editor={actionEditor} />}
      <PageHeader
        eyebrow="Operations"
        title={board?.share?.title || "Arena Schedule"}
        subtitle={<>Share arena availability and reservations with staff, trainers, and horse owners.
          {board && error && <span className="block mt-2 text-[13.5px] text-equine-clay" data-testid="arena-not-current">Not current: the board couldn't be refreshed.</span>}</>}
        action={
          <div className="flex items-center gap-3">
            <button onClick={copyLink} className="btn-secondary inline-flex items-center gap-2" data-testid="arena-copy">
              <Copy className="w-4 h-4" /> Copy link
            </button>
            <button onClick={load} className="btn-secondary inline-flex items-center gap-2" data-testid="arena-refresh">
              <RefreshCw className="w-4 h-4" /> Refresh
            </button>
            {canManage && (
              <button onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2" data-testid="arena-add">
                <Plus className="w-4 h-4" /> Add block
              </button>
            )}
          </div>
        }
      />

      {canPublish && <><OperationalRecoveryStatus editor={editor} />{editor.error && !editor.pending && <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={reviewSource}>I reviewed the board; check current sharing settings</button>}</>}
      {canPublish && (
        <Card hover={false} className="mb-6 border-equine-lilac/30 bg-equine-lilac/5" data-testid="arena-share-controls">
          <div className="flex flex-col xl:flex-row xl:items-end gap-4">
            <div className="flex-1">
              <div className="label-eyebrow-muted mb-1.5">Owner note</div>
              <textarea
                disabled={editor.disabled || !baseVersion || !board}
                value={note}
                onChange={(event) => setNote(event.target.value)}
                rows={2}
                placeholder="Note: Arena use is approved after barn confirmation."
                className="w-full bg-white border border-equine-cloud rounded-lg px-3 py-2.5 text-[13px] text-equine-ink outline-none focus:border-equine-lilac"
                data-testid="arena-share-note"
              />
            </div>
            <div className="flex items-center gap-2">
              <button type="button" onClick={() => publish(true)} disabled={sharing || editor.disabled || !baseVersion || !board || !boardCurrent} className="btn-primary inline-flex items-center gap-2 disabled:opacity-60" data-testid="arena-publish">
                <Share2 className="w-4 h-4" /> Publish
              </button>
              <button type="button" onClick={() => publish(false)} disabled={sharing || editor.disabled || !baseVersion || !board || !boardCurrent} className="btn-secondary disabled:opacity-60" data-testid="arena-pause">
                Pause sharing
              </button>
            </div>
          </div>
        </Card>
      )}

      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-[13px]">Loading arena schedule...</div></Card>
      ) : error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Arena schedule unavailable</div>
            <div className="text-[13px] text-equine-inkMuted">{error}</div>
            {/* The rows and their actions are not shown, so none is offered against a list that was not read. Other
                header actions (Add block, sharing) write on their own and are not affected. The note names actions, so
                it is said only to people who have them; others get the reason alone (an owner on an unpublished board
                gets the server's, where Refresh would not help). */}
            {canManage && <div className="text-[13px] text-equine-inkMuted mt-1" data-testid="arena-load-error">The bookings, and the actions on them, are hidden until the board loads. Use Refresh to try again.</div>}
          </div>
        </Card>
      ) : (
        <>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
            {/* G1 A14: "Live" only once the barn has published; before that, nothing is shared. */}
            <Metric label="Sharing" value={board?.share?.enabled ? "Live" : board?.share?.updated_at ? "Paused" : "Not published"} tone={board?.share?.enabled ? "success" : "warning"} />
            <Metric label="Blocks" value={stats.blocks} />
            <Metric label="Open" value={stats.open} />
            <Metric label="Reserved" value={stats.reserved} />
          </div>

          {board?.share?.note && (
            <Card hover={false} className="mb-6">
              <div className="label-eyebrow-muted mb-2">Barn note</div>
              <div className="text-[14px] text-equine-inkMuted leading-relaxed">{board.share.note}</div>
            </Card>
          )}

          <ArenaResourcesCard board={board} canManage={canManage} onSaved={load} />

          {rows.length === 0 ? (
            <Empty>
              <CalendarDays strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
              <div className="font-display text-2xl text-equine-ivory mb-1">No arena blocks shared</div>
              <div className="text-[13px] text-equine-inkMuted mb-4">
                {canManage ? "Add an availability, lesson, rental, or maintenance block." : "The barn has not published arena availability yet."}
              </div>
              {canManage && (
                <button onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2" data-testid="arena-empty-add">
                  <Plus className="w-4 h-4" /> Add first block
                </button>
              )}
            </Empty>
          ) : (
            <Card hover={false} data-testid="arena-list">
              {canManage && board?.lesson_links && <datalist id="arena-destinations">
                {(board.resources || []).map(arena => <option key={arena.name} value={arena.name} />)}
              </datalist>}
              <div className="space-y-3">
                {rows.map((row) => {
                  const status = row.status || "open";
                  return (
                    <div key={row.id} className={`rounded-xl border border-equine-hairline bg-equine-soft/55 p-4 ${savingId === row.id ? "opacity-60" : ""}`} data-testid={`arena-row-${row.id}`}>
                      <div className="flex flex-col xl:flex-row xl:items-center gap-4">
                        <div className="w-full xl:w-40 flex-shrink-0">
                          <div className="label-eyebrow-muted mb-1">{row.date || "Date TBD"}</div>
                          <div className="font-display text-2xl text-equine-ink leading-none">{row.start_time || "—"}</div>
                          <div className="text-[12px] text-equine-inkMuted mt-1">to {row.end_time || "—"}</div>
                        </div>
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-2 flex-wrap mb-1">
                            <div className="font-display text-2xl text-equine-ink truncate">{row.title || "Arena block"}</div>
                            <StatusPill tone={STATUS_TONE[status] || "info"}>{labelFor(status)}</StatusPill>
                          </div>
                          <div className="text-[13px] text-equine-inkMuted">
                            {row.arena_name || "Arena"} · {DURATION_LABEL[row.rental_duration || ""] || labelFor(row.rental_duration)}
                            {row.owner_name ? ` · ${row.owner_name}` : ""}
                            {row.horse_name ? ` · ${row.horse_name}` : ""}
                            {/* FF-19-R005 (arena_requests): the lesson this booking is for. */}
                            {board?.lesson_links && row.lesson_id && LESSON_ROLES.includes(user?.role)
                              ? <> · <Link to="/lessons" className="text-equine-deepIce" data-testid={`arena-row-lesson-${row.id}`}>Lesson</Link></> : null}
                          </div>
                          {row.notes && <div className="text-[13px] text-equine-ink mt-1">{row.notes}</div>}
                          {canManage && board?.lesson_links && LESSON_ROLES.includes(user?.role) && linking?.id !== row.id && (
                            <button type="button" onClick={() => setLinking({ id: row.id, lesson_id: row.lesson_id || "", was: row.lesson_id || "" })} className="text-[12px] text-equine-inkMuted underline min-h-[44px]" data-testid={`arena-row-link-lesson-${row.id}`}>
                              {row.lesson_id ? "Change lesson" : "Link a lesson"}
                            </button>
                          )}
                        </div>
                        {canManage && (
                          <div className="flex flex-wrap items-center gap-2 xl:justify-end">
                            <button type="button" onClick={() => setStatus(row, "open")} className="btn-secondary text-[12px] py-2 px-4" disabled={rowActionsOff || status === "open"}>Open</button>
                            <button type="button" onClick={() => setStatus(row, "reserved")} className="btn-secondary text-[12px] py-2 px-4" disabled={rowActionsOff || status === "reserved"}>Reserve</button>
                            <button type="button" onClick={() => setStatus(row, "maintenance")} className="btn-secondary text-[12px] py-2 px-4" disabled={rowActionsOff || status === "maintenance"}>Maintenance</button>
                            <button type="button" onClick={() => setStatus(row, "lesson")} className="btn-primary text-[12px] py-2 px-4 inline-flex items-center gap-1" disabled={rowActionsOff || status === "lesson"}>
                              <CheckCircle2 className="w-3.5 h-3.5" /> Lesson
                            </button>
                            {board?.lesson_links && row.lesson_id && new Date(row.lesson_start).getTime() > Date.now()
                              && ["reserved", "lesson", "private", "", null, undefined].includes(row.status) && (
                                <MoveLessonBooking row={row} disabled={rowActionsOff} execute={actionEditor.execute} />
                              )}
                            <button type="button" onClick={() => archiveRecord(row)} disabled={rowActionsOff} className="text-[12px] text-equine-clay hover:text-equine-ink px-2 disabled:opacity-50">Archive</button>
                          </div>
                        )}
                      </div>
                      {canManage && linking?.id === row.id && (
                        <div className="mt-3 flex items-center gap-2 flex-wrap">
                          <select aria-label="Lesson for this block" value={linking.lesson_id} onChange={(e) => setLinking({ ...linking, lesson_id: e.target.value })} className="flex-1 min-w-[220px] bg-equine-soft border border-equine-graphite/60 rounded-lg px-2 py-2 text-[12px]" data-testid={`arena-row-lesson-pick-${row.id}`}>
                            <option value="">No lesson</option>
                            {linking.was && !lessons.some((o) => o.v === linking.was) && <option value={linking.was}>Current lesson</option>}
                            {lessons.map((o) => <option key={o.v} value={o.v}>{o.l}</option>)}
                          </select>
                          <button type="button" onClick={() => saveLesson(row)} disabled={rowActionsOff || linking.lesson_id === linking.was} className="btn-primary text-[12px] py-2 px-4 disabled:opacity-40" data-testid={`arena-row-lesson-save-${row.id}`}>Save lesson</button>
                          <button type="button" onClick={() => setLinking(null)} className="btn-secondary text-[12px] py-2 px-4">Cancel</button>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </Card>
          )}
        </>
      )}

      <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Add arena block"
        eyebrow="Operations"
        fields={[...ADD_FIELDS, ...(Array.isArray(board?.resources) ? FOLD_FIELDS : []),
          ...(lessons.length ? [{ key: "lesson_id", label: "Lesson (optional)", kind: "select", opts: lessons, full: true }] : [])]}
        endpoint="/feature-modules/arena-schedule/records"
        initialValues={{ status: "open", visibility: "shared_with_owners" }}
        transform={(form) => ({ data: blockData(form) })}
        submitLabel="Save block"
        testidPrefix="arena-add"
        onCreated={load}
      />
    </div>
  );
}

const Metric = ({ label, value, tone }) => (
  <Card hover={false} className="p-4">
    <div className="label-eyebrow-muted mb-2">{label}</div>
    <div className="flex flex-wrap items-end justify-between gap-x-3 gap-y-2">
      <div className={`min-w-0 break-words font-display text-equine-ink leading-none ${tone ? "text-[22px] sm:text-3xl" : "text-3xl"}`}>{value}</div>
      {tone && <StatusPill tone={tone}>{String(value).toLowerCase()}</StatusPill>}
    </div>
  </Card>
);
