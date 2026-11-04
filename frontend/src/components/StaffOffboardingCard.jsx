import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card } from "./Primitives";

// FF-22-R008 (FACILITY_FEATURES=offboarding): management reviews what a staff member holds and has open, chooses who takes
// the work over, and ends their staff access here (IDENTITY_FEATURES=barn_staff_end). The server decides everything: what
// moves, whether a replacement is needed, and who can't be ended. Ending can't be undone, so it asks twice.
const newId = () => `offboard-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const words = (v) => String(v || "").replace(/_/g, " ");
const named = (row) => words(row.label || row.kind);  // shifts and time entries carry a kind and a start, no label
// A kept list, by person: what a later call reports doesn't erase what an earlier one did.
const together = (earlier = [], later = []) => [...new Map([...earlier, ...later].map((row) => [`${row.kind}:${row.id}`, row])).values()];
// The server's text here is written for an API caller; these say what a manager can do.
const REFUSED = {
  still_assigned: "Still assigned to this person. Move it by hand, then try again.",
  more_than_limit: "There's more work than one go can move. Try again to move the rest.",
};
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};

function Items({ title, rows, testid, line, note }) {
  if (!rows?.length) return null;
  return <div className="mt-3" data-testid={testid}>
    <div className="label-eyebrow mb-1">{title} ({rows.length})</div>
    {note && <p className="text-sm text-equine-inkMuted mb-1">{note}</p>}
    <ul className="text-sm text-equine-ink space-y-1">{rows.map((row, i) => <li key={`${row.kind}-${row.id}-${i}`}>{line ? line(row) : named(row)}</li>)}</ul>
  </div>;
}

export default function StaffOffboardingCard({ className = "mb-6" }) {
  const [caps, setCaps] = useState(null);
  const [unfinished, setUnfinished] = useState([]);
  const [people, setPeople] = useState(undefined);  // undefined: loading; null: could not load
  const [picked, setPicked] = useState("");
  const [preview, setPreview] = useState(null);
  const [replacement, setReplacement] = useState("");
  const [reason, setReason] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const attempt = useRef({ key: "", id: "" });
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);

  const loadPeople = useCallback(() => {
    return api.get("/staff-offboarding/people").then(({ data }) => {
      if (!live.current) return;
      setPeople(data?.people || []);
      setUnfinished(data?.unfinished || []);
    })
      .catch(() => { if (live.current) setPeople(null); });
  }, []);
  useEffect(() => {
    api.get("/staff-offboarding/capabilities").then(({ data }) => {
      if (!live.current) return;
      setCaps(data);
      if (data?.can_preview) loadPeople();
    }).catch(() => { if (live.current) setCaps(null); });
  }, [loadPeople]);

  if (!caps?.can_preview) return null;

  const reset = () => { setPreview(null); setReplacement(""); setConfirming(false); setResult(null); };
  const pick = (id) => { setPicked(id); reset(); setReason(""); };
  const reread = async () => {
    const { data } = await api.post("/staff-offboarding/preview", { staff_user_id: picked });
    if (live.current) setPreview(data);
  };
  const review = async () => {
    setBusy(true);
    try {
      await reread();
      if (live.current) { setConfirming(false); setResult(null); }
    } catch (err) {
      toast.error(refusal(err, "This person's details couldn't be read."));
    } finally {
      if (live.current) setBusy(false);
    }
  };
  const apply = async (endAnyway) => {
    const body = { staff_user_id: picked, replacement_user_id: replacement || null, reason: reason.trim() };
    const key = JSON.stringify(body);  // the same request is safe to repeat; a changed one is a new request
    if (attempt.current.key !== key) attempt.current = { key, id: newId() };
    setBusy(true);
    try {
      const { data } = await api.post("/staff-offboarding/apply", { ...body, request_id: attempt.current.id,
        preview_version: preview.preview_version, ...(endAnyway ? { end_even_if_refused: true } : {}) });
      if (!live.current) return;
      setResult((earlier) => ({ ...data, moved: together(earlier?.moved, data?.moved), left: together(earlier?.left, data?.left) }));
      setConfirming(false);
      if (["ended", "ended_previously", "not_staff_here"].includes(data?.outcome)) loadPeople();
      // Moved work changes what the server compares against, so the next step must carry a fresh review. Someone who
      // has already left this barn's home staff can't be reviewed again; the server finishes them without one.
      else await reread().catch(() => {});
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (detail?.code === "preview_changed" && detail.preview && live.current) { setPreview(detail.preview); setConfirming(false); }
      toast.error(refusal(err, "Nothing was confirmed. You can try again."));
    } finally {
      if (live.current) setBusy(false);
    }
  };

  const name = preview?.person?.name;
  const finished = result && ["ended", "ended_previously", "not_staff_here"].includes(result.outcome);
  // Someone whose access ended with their trainer connections still open has left the list, so they're offered here.
  const finishRun = async (row) => {
    setBusy(true);
    try {
      const { data } = await api.post("/staff-offboarding/finish", { request_id: row.request_id });
      if (["ended", "ended_previously"].includes(data?.outcome)) toast.success(`${row.name}'s trainer connections have ended.`);
      else toast.error(`That didn't finish for ${row.name}. Try again.`);
    } catch (err) {
      toast.error(refusal(err, "That didn't finish. You can try again."));
    } finally {
      if (live.current) await loadPeople();  // before the button returns: someone else may have finished it
      if (live.current) setBusy(false);
    }
  };
  return <Card hover={false} className={className} data-testid="staff-offboarding">
    <div className="label-eyebrow mb-1">Offboard a staff member</div>
    <p className="text-sm text-equine-inkMuted mb-3">Review what someone holds and has open, hand it over, and end their staff access at this barn.</p>
    {unfinished.map((row) => <div key={row.request_id} role="alert" className="text-sm mb-3" data-testid={`staff-offboarding-unfinished-${row.id}`}>
      Offboarding {row.name} didn't finish, and their trainer connections are still open.{" "}
      <button type="button" className="underline min-h-[44px]" disabled={busy} onClick={() => finishRun(row)} data-testid={`staff-offboarding-finish-${row.id}`}>Try again</button>
    </div>)}
    {people === undefined ? <p role="status" className="text-sm">Loading staff…</p>
      : people === null ? <p role="alert" className="text-sm" data-testid="staff-offboarding-load-failed">Staff couldn't be loaded. Reload the page to try again.</p>
      : !people.length ? <p className="text-sm" data-testid="staff-offboarding-none">There's nobody here to offboard.</p>
      : <div className="flex gap-2 flex-wrap items-end">
        <label className="block flex-1 min-w-[220px]"><div className="label-eyebrow mb-1.5">Staff member</div>
          <select value={picked} disabled={busy} onChange={(e) => pick(e.target.value)} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2" data-testid="staff-offboarding-person">
            <option value="">Choose a person…</option>
            {people.map((p) => <option key={p.id} value={p.id}>{p.name} ({words(p.role)}){p.membership_status === "active" ? "" : `, ${words(p.membership_status)}`}</option>)}
          </select></label>
        <button type="button" className="btn-secondary min-h-[44px]" disabled={!picked || busy} onClick={review} data-testid="staff-offboarding-review">Review</button>
      </div>}

    {preview && !finished && <div className="mt-4" data-testid="staff-offboarding-preview">
      <Items title="Access they hold" rows={preview.access?.received} testid="staff-offboarding-received" />
      <Items title="Access they gave others" rows={preview.access?.given} testid="staff-offboarding-given" />
      <Items title="Open work" rows={preview.open_work} testid="staff-offboarding-work" />
      <Items title="Scheduled" rows={preview.scheduled} testid="staff-offboarding-scheduled" line={(row) => `${named(row)}${row.start ? `, ${String(row.start).slice(0, 10)}` : ""}`} />
      <Items title="Training enrollments still open" rows={preview.enrollments} testid="staff-offboarding-enrollments" note="These stay in place. Ending their access doesn't end them." />
      {!Object.values(preview.counts || {}).some(Boolean) && !preview.enrollments?.length && <p className="text-sm mt-2" data-testid="staff-offboarding-clear">Nothing is assigned to {name}.</p>}
      {preview.truncated?.length > 0 && <p className="text-sm mt-2" data-testid="staff-offboarding-truncated">This shows the newest {preview.limit_per_kind} of each kind. There's more than that.</p>}
      {caps.can_apply ? <div className="mt-4 space-y-3">
        <label className="block"><div className="label-eyebrow mb-1.5">Who takes over their work</div>
          <select value={replacement} disabled={busy || Boolean(result)} onChange={(e) => { setReplacement(e.target.value); setConfirming(false); }} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2" data-testid="staff-offboarding-replacement">
            <option value="">Nobody</option>
            {(preview.replacement_candidates || []).map((p) => <option key={p.id} value={p.id}>{p.name} ({words(p.role)})</option>)}
          </select></label>
        <label className="block"><div className="label-eyebrow mb-1.5">Reason</div>
          <textarea value={reason} maxLength={500} disabled={busy || Boolean(result)} onChange={(e) => { setReason(e.target.value); setConfirming(false); }} rows={2} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2" data-testid="staff-offboarding-reason" /></label>
        {result ? null : !confirming ? <button type="button" className="btn-secondary min-h-[44px]" disabled={busy || !reason.trim()} onClick={() => setConfirming(true)} data-testid="staff-offboarding-continue">Continue</button>
          : <div role="alert" className="rounded-lg border border-equine-clay/40 p-3" data-testid="staff-offboarding-confirm">
            <p className="text-sm mb-2">This ends {name}'s staff access at this barn now and moves their work. It can't be undone here.</p>
            <div className="flex gap-2 flex-wrap">
              <button type="button" className="btn-primary min-h-[44px]" disabled={busy} onClick={() => apply(false)} data-testid="staff-offboarding-apply">End staff access</button>
              <button type="button" className="btn-secondary min-h-[44px]" disabled={busy} onClick={() => setConfirming(false)} data-testid="staff-offboarding-cancel">Cancel</button>
            </div>
          </div>}
      </div> : <p className="text-sm mt-3" data-testid="staff-offboarding-review-only">You can review this here. Ending staff access isn't turned on for this barn.</p>}
    </div>}

    {result && <div className="mt-4" data-testid="staff-offboarding-result">
      {result.outcome === "not_staff_here" ? <p className="text-sm" data-testid="staff-offboarding-outcome">This person is no longer staff here.</p>
        : finished ? <p className="text-sm" data-testid="staff-offboarding-outcome">{name}'s staff access here has ended.</p>
        : result.outcome === "connections_open" ? <p className="text-sm" role="alert" data-testid="staff-offboarding-outcome">{name}'s staff access here has ended, but their trainer connections didn't. Try again.</p>
        : result.outcome === "work_refused" ? <p className="text-sm" data-testid="staff-offboarding-outcome">{name}'s access hasn't ended, because some work couldn't be moved.</p>
        : <p className="text-sm" role="alert" data-testid="staff-offboarding-outcome">{result.moved?.length ? "Their work moved, but their access didn't end." : "Their access didn't end."} Try again.</p>}
      {result.note && <p className="text-sm mt-2" data-testid="staff-offboarding-note">{result.note}</p>}
      <Items title="Moved" rows={result.moved} testid="staff-offboarding-moved" />
      <Items title="Couldn't be moved" rows={result.refused} testid="staff-offboarding-refused" line={(row) => `${named(row)}: ${REFUSED[row.code] || row.message}`} />
      <Items title="Left to do by hand" rows={result.left} testid="staff-offboarding-left" line={(row) => `${named(row)}: ${row.how}`} />
      {!finished && <div className="flex gap-2 flex-wrap mt-3">
        {["work_moved_not_ended", "connections_open"].includes(result.outcome) && <button type="button" className="btn-secondary min-h-[44px]" disabled={busy} onClick={() => apply(false)} data-testid="staff-offboarding-retry">Try again</button>}
        <button type="button" className="btn-secondary min-h-[44px]" disabled={busy} onClick={review} data-testid="staff-offboarding-again">Review again</button>
        {result.outcome === "work_refused" && <button type="button" className="btn-secondary min-h-[44px]" disabled={busy} onClick={() => apply(true)} data-testid="staff-offboarding-anyway">End access anyway</button>}
      </div>}
      {finished && <button type="button" className="btn-secondary min-h-[44px] mt-3" onClick={() => pick("")} data-testid="staff-offboarding-done">Done</button>}
    </div>}
  </Card>;
}
