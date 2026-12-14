// G1 WS-E (ES-FEAT-CARE-016): a care-plan change with a reason and an
// effective date; the values it replaced stay on the record. Staff see the
// values; the owner sees which fields changed, when and why.
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { ClipboardList } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../lib/api";
import { Card } from "./Primitives";
import OwnerReadsHint from "./OwnerReadsHint";

const SECTIONS = { feeding: "Feeding", hay_access: "Hay", turnout: "Turnout", stall_bedding: "Stall & bedding", handling_behavior: "Behavior & handling", riding_training: "Riding & training" };
const FIELDS = {
  feeding: ["grain_feed_type", "amount_value", "amount_unit", "schedule", "supplements", "meds_with_feed", "special_handling_notes"],
  hay_access: ["hay_type", "quantity_per_feeding", "quantity_value", "quantity_unit", "access_type", "slow_feeder_used"],
  turnout: ["schedule", "pasture_paddock_assignment", "turnout_group", "buddies", "required_apparel"],
  stall_bedding: ["bedding_type", "bedding_depth_preference", "muck_schedule", "stall_safety_notes"],
  handling_behavior: ["handling_notes", "staff_only_warnings"],
  riding_training: ["exercise_restrictions", "weekly_work_plan", "conditioning_plan"],
};
// staff_only_warnings keeps its stored name; the owner reads it (founder, 31 Oct 2026 15:21Z), so no screen calls it staff-only.
const FIELD_NAMES = { staff_only_warnings: "handling warnings" };
const humanize = (v) => FIELD_NAMES[v] || String(v || "").replace(/_/g, " ");
const show = (v) => (v == null || v === "" ? "—" : Array.isArray(v) ? v.join(", ") : typeof v === "object" ? JSON.stringify(v) : String(v));
const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13.5px]";

// #1888, the lead's review of 93696836 (items 3, 5 and 7): what a completed save says about the owner, from its answer
// (the direct answer or, after Check saved action, its receipt): told only when its update was published to someone, and
// then who can read it now. A receipt from before readers were recorded says only that the owner was told.
const readerNames = (people) => people.map((person) => person.name).join(", ");
export function changeNotice(ack, notify) {
  const told = typeof ack?.owner_told === "boolean" ? ack.owner_told : notify;
  const readers = Array.isArray(ack?.owner_readers) ? ack.owner_readers : null;
  if (told) {
    if (!readers) return "Care plan changed; the owner has been told";
    return readers.length ? `Care plan changed; the owner update is published. Read by: ${readerNames(readers)}`
      : "Care plan changed; the owner update is published, but no one can read it now";
  }
  if (readers) return "Care plan changed; no one reads this horse's updates yet, so no one was told";
  return notify ? "Care plan changed; the owner was not told" : "Care plan changed";
}

// #1888, the lead's ruling on 4015cd75 (item 2): the form holds a save that tells the owner, and the person may no longer
// tell the owner, so the form does not open (plan_fields_only) and Check saved action is refused. This asks, by the
// form's own context, only whether their change was saved, then clears the held save when they choose, and the form
// opens again for a plain change. It never shows the owner's copy, its readers or the held input.
const HELD_SAVE = "/recovery-drafts/held-save";
// Refusals that end the exit (they may tell the owner again, the draft holds no told save, or there is none): the form
// is opened again rather than left closed (the fresh review of ed8b7a82, finding 6).
const EXIT_ENDED = new Set(["held_save_still_yours", "held_save_not_told", "recovery_not_found"]);
// The lead's ruling on 6c169ce1 (#1888, comment 7635444671): an answer says one of three things of the change. Saved
// where the save is proven; Not saved only where the server holds no claim of it; Not confirmed where it was claimed
// with no history row or completed result: it may still be running, or may have stopped part way, so the change may be
// partly recorded (as the direct save's care_plan_change_unfinished says). The words name both (the fresh review of
// e5c7b5e6, finding 4), so a plan with nothing on it yet is not taken as not saved.
const EXIT_OUTCOMES = {
  saved: "Saved: your change is on the care plan. Clearing the held save keeps it.",
  not_saved: "Not saved: your change is not on the care plan. Clearing the held save discards it.",
  not_confirmed: "Not confirmed: your save may still be running, or your change may be partly recorded. Check the care plan and its history before recording it again. Clearing the held save leaves the care plan as it is.",
};
// Once cleared: on the form, which opens again for a plain change, and for someone plan-only, who has no form here.
const EXIT_CLEARED = {
  form: { saved: "Held save cleared. Your change stays on the care plan; you can record a plain change.",
    not_saved: "Held save cleared. That change was not saved; you can record a plain change.",
    not_confirmed: "Held save cleared. Your save may still be running, or your change may be partly recorded: check the care plan and its history before you record a plain change." },
  planOnly: { saved: "Held save cleared. Your change stays on the care plan.",
    not_saved: "Held save cleared. That change was not saved.",
    not_confirmed: "Held save cleared. Your save may still be running, or your change may be partly recorded: check the care plan and its history." },
};
// An answer says one of those and whether the held save is cleared; anything else is no answer.
const exitAnswer = (data) => Object.keys(EXIT_OUTCOMES).includes(data?.change) && typeof data?.cleared === "boolean";
// The fresh review of 4cb684ee (finding 4): someone plan-only has no care-plan form here, so their exit, its toasts and
// its endings name none (the server's messages say "Open the form").
const PLAN_ONLY_ENDINGS = { held_save_still_yours: "You may tell the owner again. Reload the page to use the care-plan form.",
  held_save_not_told: "No held save that tells the owner is left to check.", recovery_not_found: "No held save that tells the owner is left to check." };

function HeldTellExit({ editor, onEnded, planOnly = false }) {
  const [answer, setAnswer] = useState(null);
  const [working, setWorking] = useState(false);
  const [failure, setFailure] = useState("");
  const titleId = useId();
  const ended = () => { editor.reopen(); onEnded(); };
  const ask = async (clear) => {
    setWorking(true); setFailure("");
    if (!clear) setAnswer(null);   // a new Check: no earlier outcome (or its Clear) stands beside its answer
    // The fresh review of 21ec116f (finding 7): an answer for a form this panel no longer shows (another horse or
    // barn) is dropped, as the panel's other requests are.
    const current = editor.capture();
    // The fresh review of d12c6616 (finding 4): a Clear that fails says it could not be cleared, not checked.
    const unanswered = clear ? "The held save could not be cleared. Try again." : "The held save could not be checked. Try again.";
    try {
      const { data } = await api.post(HELD_SAVE, { ...editor.recoveryContext, clear }, editor.requestConfig);
      if (!current()) return;
      if (!exitAnswer(data)) { setFailure(unanswered); return; }   // finding 8
      setAnswer(data);
      if (data.cleared) {
        toast.success(EXIT_CLEARED[planOnly ? "planOnly" : "form"][data.change]);
        ended();
      }
    } catch (err) {
      if (!current()) return;
      const detail = err?.response?.data?.detail;
      if (EXIT_ENDED.has(detail?.code)) { toast.error(planOnly ? PLAN_ONLY_ENDINGS[detail.code] : detail.message); ended(); return; }
      // A refusal whose detail is plain text (a read-only barn's) is shown in its own words.
      setFailure((typeof detail === "string" && detail) || detail?.message || unanswered);
    } finally { setWorking(false); }
  };
  return (
    <div role="region" aria-labelledby={titleId} className="rounded-lg border border-equine-hairline p-3 mb-3 text-[13px]" data-testid="care-plan-held-save">
      <div id={titleId} className="label-eyebrow mb-1">Held save: tells the owner</div>
      <p className="text-equine-ink">{planOnly
        ? "The care plan holds a save of yours that tells the owner, and you can no longer tell the owner. Check whether your change was saved, then clear the held save. The plan changes you may make are under Edit on the Care Ledger."
        : "This form holds a save that tells the owner, and you can no longer tell the owner, so the form can't open with it. Check whether your change was saved, then clear the held save to record a plain change."}</p>
      {/* Always there and empty until an answer, so a screen reader announces the answer written into it. */}
      <p role="status" className={answer ? "text-equine-ink mt-2" : undefined} data-testid="care-plan-held-save-outcome">{answer ? EXIT_OUTCOMES[answer.change] : ""}</p>
      {failure && <p role="alert" className="text-equine-ink mt-2" data-testid="care-plan-held-save-failure">{failure}</p>}
      <div className="flex gap-2 mt-2">
        <button type="button" className="btn-secondary" disabled={working} onClick={() => ask(false)}>Check held save</button>
        {answer && <button type="button" className="btn-secondary" disabled={working} onClick={() => ask(true)}>Clear held save</button>}
      </div>
    </div>
  );
}

// Visits already landed on #care-plan-changes, kept outside the component so a remount remembers (one entry per link).
const LANDED_VISITS = new Set();

export default function CarePlanChangesPanel({ horseId, canEdit = false, planOnly = false, ownerView = false, className = "" }) {
  const [history, setHistory] = useState(null);
  const historyRequest = useRef(0);
  const editorRef = useRef(null);
  const historyKey = JSON.stringify([horseId, ownerView]);
  const [section, setSection] = useState("feeding");
  const [field, setField] = useState("grain_feed_type");
  const [value, setValue] = useState("");
  const [reason, setReason] = useState("");
  const [effective, setEffective] = useState("");
  // FF-11-R005 (#1615; lead CQ10, #1700): off until the person chooses to tell the owner, and then the exact text and
  // who reads it are shown first; the save sends exactly what was shown, and any edit asks for it to be shown again.
  const [notify, setNotify] = useState(false);
  const [ownerCopy, setOwnerCopy] = useState(null);
  const [busy, setBusy] = useState(false);
  // B12 review (A-C): every edit is a new revision of the form, even one that puts a field back as it was, and so is
  // every request to show the owner's copy, a restore and a lock. A copy is kept only for the revision it was asked at
  // and while the editor context it was asked in still holds, so neither a copy shown before an edit, nor an older or
  // late answer, ever stands for the form after it.
  const revision = useRef(0);
  const revise = () => { revision.current += 1; setOwnerCopy(null); };
  const edit = set => (e) => { revise(); set(e.target.value); };

  const editor = useCareEditor({ name: "plan_change", subjectId: horseId,
    form: { section, field, value, reason, effective, notify },
    setForm: saved => { revise(); setSection(saved.section || "feeding"); setField(saved.field || "grain_feed_type"); setValue(saved.value || ""); setReason(saved.reason || ""); setEffective(saved.effective || ""); setNotify(false); },
    enabled: canEdit && !ownerView, label: "Care-plan change",
    // Item 7: a save completed directly or through Check saved action reports what happened to the owner update and
    // clears the form, once, here (the editor calls this on both paths).
    onSuccess: (ack) => { toast.success(changeNotice(ack, notify)); revise(); setValue(""); setReason(""); setNotify(false); load(); },
    onLock: () => { historyRequest.current += 1; setHistory(null); revise(); },
    // #1888, Question 1 (approved 9 Dec 2026): a held save is sent again, identically and once, after its receipt read
    // finds the claim, so a lost link or an owner email that failed to queue is repaired from here.
    resendOnRecovery: true });
  editorRef.current = editor;
  // The fresh review of 21ec116f (finding 1): someone plan-only (turnout-plan authority, not a barn manager: a manager
  // demoted on the same account) has no form here, so no open refuses them and the exit would never show. The panel asks
  // the exit once, by the form's context and clearing nothing, whether a save that tells the owner is held for them, and
  // offers it only then. Its answer says nothing more than what is known of the change: saved, not saved or not confirmed.
  const heldProbe = planOnly && !canEdit && !ownerView && !!horseId;
  const probeKey = JSON.stringify(editor.recoveryContext);
  const [heldFor, setHeldFor] = useState(null);
  useEffect(() => {
    const active = editorRef.current;
    if (!heldProbe || active.locked) return undefined;
    const current = active.capture();
    let live = true;
    (async () => {
      try {
        const { data } = await api.post(HELD_SAVE, { ...active.recoveryContext, clear: false }, active.requestConfig);
        if (live && current() && exitAnswer(data) && data.cleared === false) setHeldFor(probeKey);
      } catch {
        // No held save (404), none that tells the owner (409), or no answer: nothing to offer, and the page stands.
      }
    })();
    return () => { live = false; };
  }, [heldProbe, probeKey, editor.locked]);
  const headingRef = useRef(null);
  const exitEnded = () => { setHeldFor(null); headingRef.current?.focus(); };
  const showHeldExit = !ownerView && ((canEdit && editor.recovery?.openFailed && editor.recovery?.code === "plan_fields_only")
    || (heldProbe && !editor.locked && heldFor === probeKey));   // withdrawn once the editor locks (finding 5 of 4cb684ee)
  const shownCopy = ownerCopy && ownerCopy.horseId === horseId && !editor.locked && ownerCopy.current() ? ownerCopy : null;
  const read = editor.read;
  const load = useCallback(async () => {
    const active = editorRef.current;
    const request = ++historyRequest.current;
    const current = active.capture();
    if (!horseId || active.locked || !current()) { setHistory(null); return; }
    const retainedData = previous => previous?.key === historyKey && previous.current() ? previous.data : null;
    setHistory(previous => ({ key: historyKey, current, phase: "loading", data: retainedData(previous) }));
    // Keep the editor's authority-bound GET adapter. The sequence also prevents
    // an older refresh from replacing a newer result in the same context.
    const isCurrent = () => request === historyRequest.current && current() && !editorRef.current.locked;
    try {
      const response = await read(`/horse-ledger/${horseId}/care-plan-changes`);
      if (!isCurrent()) return;
      if (!Array.isArray(response?.data?.changes)) throw new Error("Care-plan history is unavailable.");
      setHistory({ key: historyKey, current, phase: "ready", data: response.data });
    } catch (failure) {
      if (!isCurrent()) return;
      // An explicit access denial or missing subject cannot authorize retained
      // history, even if the editor has not received a context-lock event yet.
      const discard = [401, 403, 404].includes(failure?.response?.status);
      setHistory(previous => ({ key: historyKey, current, phase: "unavailable", data: discard ? null : retainedData(previous) }));
    }
  }, [horseId, historyKey, read]);
  useEffect(() => {
    load();
    return () => { historyRequest.current += 1; };
  }, [load]);
  // The merge form links here as ?tab=care#care-plan-changes, where the other profile's urgent change is listed
  // (CareLedgerTab's #care-plan is the tab's top). The changes load after the ledger, so land on the card once they have,
  // and once per visit: CareLedgerTab's own reloads (a save, a synced daily check) mount this panel again, and must not
  // jump the page. A visit is the history entry (React Router keys each one); following the link again is a new one.
  const ready = history?.phase === "ready";
  useEffect(() => {
    if (!ready || window.location.hash !== "#care-plan-changes") return;
    const visit = window.history.state?.key ?? window.location.href;
    if (LANDED_VISITS.has(visit)) return;
    LANDED_VISITS.add(visit);
    document.getElementById("care-plan-changes")?.scrollIntoView?.({ block: "start" });
  }, [ready]);
  const fields = FIELDS[section] || [];

  const showOwnerCopy = async () => {
    if (!reason.trim() || editor.locked) return;
    revise();
    const request = revision.current;
    const current = editor.capture();
    // Only the latest request, for this revision and in the context it was asked in, is applied; any other answer,
    // success or refusal, is dropped without a word.
    const isCurrent = () => request === revision.current && current() && !editorRef.current.locked;
    try {
      const response = await api.post(`/horse-ledger/${horseId}/care-plan-changes/owner-preview`,
        { sections: { [section]: { [field]: value } }, reason: reason.trim(), effective_date: effective || null }, editor.requestConfig);
      if (!isCurrent()) return;
      setOwnerCopy({ ...response.data, horseId, current });
    } catch (err) {
      if (!isCurrent()) return;
      const detail = err?.response?.data?.detail;
      toast.error(detail?.message || detail || "Could not show what the owner will read");
    }
  };

  const submit = async (e) => {
    e.preventDefault(); if (!reason.trim() || editor.disabled || (notify && !shownCopy)) return; setBusy(true);
    try {
      const told = notify && shownCopy ? { owner_copy: shownCopy.body, owner_reviewed_version: shownCopy.reviewed_version,
        owner_audience_user_ids: shownCopy.audience_user_ids } : {};
      const result = await editor.execute("save", { sections: { [section]: { [field]: value } }, reason: reason.trim(), effective_date: effective || null, notify_owner: notify, ...told });
      // Not saved: the editor shows why (a refusal, or a held save to check). The owner's copy may have changed since it
      // was shown, so it is shown again before another save tells the owner. Saved, the editor's onSuccess has reported
      // it (above): the receipt says whether the owner was told (#1888), whichever save it answers.
      if (!result && notify) revise();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(detail?.message || detail || "Could not record the change");
    }
    finally { setBusy(false); }
  };

  // Hide prior-context history during render, before the lock effect runs.
  const contextUnavailable = !horseId || editor.locked || (history?.key === historyKey && !history.current());
  const visibleHistory = !contextUnavailable && history?.key === historyKey && history.current() ? history : null;
  const data = visibleHistory?.data;
  const phase = visibleHistory?.phase || "loading";
  const changes = data?.changes || [];
  const historyMessage = contextUnavailable ? "Care-plan history is unavailable in this context."
    : phase === "loading" ? (data ? "Refreshing care-plan history. Showing the last successfully loaded history; it may be out of date." : "Loading care-plan history…")
    : phase === "unavailable" ? (data ? "Could not refresh care-plan history. Showing the last successfully loaded history; it may be out of date." : "Care-plan history is unavailable. Try again.")
    : null;
  return (
    <Card id="care-plan-changes" className={className} data-testid="care-plan-changes">
      <div className="label-eyebrow mb-1">Care plan</div>
      <h3 ref={headingRef} tabIndex={-1} data-testid="care-plan-changes-heading" className="font-display text-2xl text-equine-ivory flex items-center gap-2 focus:outline-none"><ClipboardList className="w-5 h-5 text-equine-lilac" /> Care-plan changes</h3>
      <p className="text-[12.5px] text-equine-inkMuted mt-1 mb-3">{ownerView ? "Changes the barn made to this horse's routine, with the reason and the date they took effect." : "A change with its reason and effective date; what it replaced stays on the record, and the owner can be told."}</p>
      <CareEditorStatus editor={editor} />
      {showHeldExit && <HeldTellExit editor={editor} onEnded={exitEnded} planOnly={heldProbe} />}
      {canEdit && !ownerView && (
        <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-4 gap-3 mb-4" data-testid="care-plan-change-form">
          <label className="block"><div className="label-eyebrow mb-1.5">Section</div><select disabled={editor.busy || editor.pending || editor.locked} value={section} onChange={(e) => { revise(); setSection(e.target.value); setField((FIELDS[e.target.value] || [])[0]); }} data-testid="care-plan-section" className={input}>{Object.entries(SECTIONS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
          <label className="block"><div className="label-eyebrow mb-1.5">Field</div><select disabled={editor.busy || editor.pending || editor.locked} value={field} onChange={edit(setField)} data-testid="care-plan-field" className={input}>{fields.map((f) => <option key={f} value={f}>{humanize(f)}</option>)}</select></label>
          <div className="md:col-span-2"><label className="block"><div className="label-eyebrow mb-1.5">New value</div><input disabled={editor.busy || editor.pending || editor.locked} value={value} onChange={edit(setValue)} data-testid="care-plan-value" className={input} /></label><OwnerReadsHint horseId={horseId} /></div>
          <div className="md:col-span-2"><label className="block"><div className="label-eyebrow mb-1.5">Reason (required)</div><input disabled={editor.busy || editor.pending || editor.locked} value={reason} onChange={edit(setReason)} data-testid="care-plan-reason" className={input} /></label><OwnerReadsHint horseId={horseId} /></div>
          <label className="block"><div className="label-eyebrow mb-1.5">Effective from</div><input disabled={editor.busy || editor.pending || editor.locked} type="date" value={effective} onChange={edit(setEffective)} data-testid="care-plan-effective" className={input} /></label>
          <div className="flex items-end gap-3">
            <label className="flex items-center gap-2 text-[12.5px] text-equine-inkMuted pb-2"><input disabled={editor.busy || editor.pending || editor.locked} type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} data-testid="care-plan-notify" /> Tell the owner</label>
            <button type="submit" disabled={!reason.trim() || busy || editor.disabled || (notify && !shownCopy)} data-testid="care-plan-submit" className="btn-primary flex-1 disabled:opacity-40">Record change</button>
          </div>
          {notify && (
            <div className="md:col-span-4 rounded-lg border border-equine-hairline p-3 text-[13px]" data-testid="care-plan-owner-step">
              {shownCopy ? (
                <>
                  <div className="label-eyebrow mb-1">
                    {shownCopy.audience?.length ? "The owner will read"
                      : shownCopy.audience_user_ids?.length ? "No one can read this now" : "No owner reads this yet"}
                  </div>
                  <p className="text-equine-ink" data-testid="care-plan-owner-copy">{shownCopy.body}</p>
                  <p className="text-equine-inkMuted mt-1" data-testid="care-plan-owner-audience">
                    {shownCopy.audience?.length ? `Read by: ${readerNames(shownCopy.audience)}`
                      : shownCopy.audience_user_ids?.length ? "No one can read this update now." : "No one reads this horse's updates yet."}
                  </p>
                </>
              ) : (
                <button type="button" onClick={showOwnerCopy} disabled={!reason.trim() || editor.busy || editor.pending || editor.locked}
                  className="text-equine-ink underline disabled:opacity-40" data-testid="care-plan-owner-preview">Show what the owner will read</button>
              )}
            </div>
          )}
        </form>
      )}
      {historyMessage && <div role="status" className="text-[13px] text-equine-inkMuted" data-testid="care-plan-history-state">{historyMessage}</div>}
      <button type="button" onClick={load} disabled={contextUnavailable || phase === "loading"} className="text-[13px] text-equine-ink underline disabled:opacity-40 mb-3" data-testid="care-plan-history-retry">{phase === "unavailable" ? "Retry history" : "Refresh history"}</button>
      {data && changes.length === 0 && <div className="text-[13px] text-equine-inkMuted" data-testid={phase === "ready" ? "care-plan-changes-empty" : "care-plan-changes-previous-empty"}>{phase === "ready" ? "No care-plan changes recorded." : "No changes were recorded in the last successfully loaded history."}</div>}
      {changes.map((c) => (
        <div key={c.id} className="py-3 hairline" data-testid={`care-plan-change-${c.id}`}>
          {ownerView ? (
            <div className="text-equine-ivory text-[13.5px]">{Object.entries(c.fields || {}).map(([s, ks]) => `${SECTIONS[s] || humanize(s)}: ${ks.map(humanize).join(", ")}`).join(" · ")}</div>
          ) : Object.entries(c.sections || {}).map(([s, body]) => Object.entries(body).map(([k, v]) => (
            <div key={`${s}.${k}`} className="text-equine-ivory text-[13.5px]"><span className="text-equine-inkMuted">{SECTIONS[s] || humanize(s)} · {humanize(k)}:</span> <span className="line-through text-equine-inkMuted">{show(c.previous?.[s]?.[k])}</span> → {show(v)}</div>
          )))}
          <div className="text-[12.5px] text-equine-inkMuted mt-0.5">From {fmtDate(c.effective_date)}{c.reason ? ` · ${c.reason}` : ""}{c.created_by_name ? ` · by ${c.created_by_name}` : ""}{!ownerView && c.owner_told ? " · owner told" : ""}</div>
        </div>
      ))}
    </Card>
  );
}
