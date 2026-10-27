import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card } from "./Primitives";

// FF-22-R003 (FACILITY_FEATURES=payroll_rules), founder decision 27 Oct (final):
// each barn sets paid or unpaid breaks, rounding and a weekly overtime
// threshold, from an effective date forward; the regular/overtime split is an
// estimate for the payroll provider, beside the exact recorded minutes. Nothing
// here pays anyone or changes a time entry. Renders nothing when the switch is off.
const DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const refusal = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
// The person's own calendar day, not UTC's (an evening in the US is already tomorrow in UTC).
const isoDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

export default function PayrollRulesCard() {
  const [caps, setCaps] = useState(null);
  const [rules, setRules] = useState(null);
  const [form, setForm] = useState(null);
  const edited = useRef(new Set()); // fields the manager changed, kept when the date changes
  const [period, setPeriod] = useState(() => {
    const end = new Date();
    const start = new Date(end);
    start.setDate(start.getDate() - 13); // calendar days, so a clock change never shifts the range
    return { start_date: isoDay(start), end_date: isoDay(end) };
  });
  const [summary, setSummary] = useState(null);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  const loadRules = useCallback(async () => {
    try {
      const { data } = await api.get("/payroll-rules");
      if (!live.current) return;
      setRules(data);
      setSummary(null); // hours on screen were computed under the rules just replaced
      edited.current = new Set();
      setForm({ breaks: data.breaks, rounding_minutes: data.rounding_minutes,
        overtime_weekly_hours: data.overtime_weekly_hours ?? "", workweek_starts: data.workweek_starts, effective_from: "" });
    } catch { if (live.current) setRules(null); }
  }, []);
  useEffect(() => {
    api.get("/payroll-rules/capabilities").then((r) => {
      if (!live.current) return;
      setCaps(r.data);
      if (r.data?.enabled) loadRules();
    }).catch(() => { if (live.current) setCaps(null); });
  }, [loadRules]);
  if (!caps?.enabled || !rules || !form) return null;

  const save = async () => {
    if (busy) return;
    if (!form.effective_from) { toast.error("Choose the date these rules apply from (the start of a workweek)."); return; }
    setBusy(true);
    try {
      await api.put("/payroll-rules", { version: rules.version, breaks: form.breaks, rounding_minutes: Number(form.rounding_minutes),
        overtime_weekly_hours: form.overtime_weekly_hours === "" ? null : Number(form.overtime_weekly_hours),
        workweek_starts: form.workweek_starts, ...(form.effective_from ? { effective_from: form.effective_from } : {}) });
      toast.success("Pay rules saved.");
      setSummary(null);
      loadRules();
    } catch (err) {
      toast.error(refusal(err, "The pay rules could not be saved."));
      // Someone else changed the rules: reload. Anything else (a date to fix, say): keep the edits.
      if (err?.response?.status === 409) loadRules();
    } finally { if (live.current) setBusy(false); }
  };
  const edit = (field) => (e) => { edited.current.add(field); setForm({ ...form, [field]: e.target.value }); };
  const compute = async (event) => {
    event.preventDefault();
    try { const { data } = await api.post("/payroll-rules/summary", period); if (live.current) setSummary(data); }
    catch (err) { toast.error(refusal(err, "Hours could not be computed.")); }
  };

  return (
    <Card hover={false} className="mb-6" data-testid="payroll-rules">
      <div className="label-eyebrow-muted mb-3">Pay rules and overtime</div>
      <div className="flex flex-wrap gap-2 items-end mb-3">
        {/* The date first: choosing it shows the rules in force then, which the fields that follow change. */}
        {caps.can_set && <>
          <label className="text-[12px] text-equine-inkMuted">From (start of a workweek)
            <input type="date" className="input block" required value={form.effective_from} onChange={(e) => {
              // Show the rules in force on that date (a change already scheduled before it, or today's).
              const day = e.target.value;
              const base = [...(rules.scheduled || [])].filter((r) => day && r.effective_from <= day).pop() || rules;
              const fresh = { breaks: base.breaks, rounding_minutes: base.rounding_minutes, overtime_weekly_hours: base.overtime_weekly_hours ?? "",
                workweek_starts: base.workweek_starts };
              // Fields the manager already changed keep their value; the rest show the rules in force then.
              edited.current.forEach((field) => { fresh[field] = form[field]; });
              setForm({ ...fresh, effective_from: day });
            }} />
          </label>
        </>}
        <label className="text-[12px] text-equine-inkMuted">Breaks
          <select className="input block" disabled={!caps.can_set || !form.effective_from} value={form.breaks} onChange={edit("breaks")}>
            <option value="unpaid">Unpaid (subtracted)</option><option value="paid">Paid (not subtracted)</option>
          </select>
        </label>
        <label className="text-[12px] text-equine-inkMuted">Rounding
          <select className="input block" disabled={!caps.can_set || !form.effective_from} value={form.rounding_minutes} onChange={edit("rounding_minutes")}>
            <option value={0}>None</option><option value={5}>Nearest 5 minutes</option><option value={15}>Nearest 15 minutes</option>
          </select>
        </label>
        <label className="text-[12px] text-equine-inkMuted">Overtime after (hours a week)
          <input type="number" min={1} max={168} className="input block w-28" disabled={!caps.can_set || !form.effective_from} placeholder="None"
            value={form.overtime_weekly_hours} onChange={edit("overtime_weekly_hours")} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">Week starts
          <select className="input block" disabled={!caps.can_set || !form.effective_from} value={form.workweek_starts} onChange={edit("workweek_starts")}>
            {DAYS.map((d) => <option key={d} value={d}>{d[0].toUpperCase() + d.slice(1)}</option>)}
          </select>
        </label>
        {caps.can_set && <>
          <button type="button" className="btn-secondary" disabled={busy} onClick={save}>Save pay rules</button>
        </>}
      </div>
      <div className="text-[12px] text-equine-inkMuted mb-3" data-testid="payroll-rules-effective">
        In force since {rules.effective_from === "0001-01-01" ? "the start" : rules.effective_from}. A change applies from its date forward; past weeks keep the rules they had.
        {(rules.scheduled || []).map((r) => ` From ${r.effective_from}: breaks ${r.breaks}, rounding ${r.rounding_minutes || "none"}, overtime after ${r.overtime_weekly_hours ?? "none"}.`).join("")}
      </div>
      <form onSubmit={compute} className="flex flex-wrap gap-2 items-end mb-3" data-testid="payroll-summary-form">
        <label className="text-[12px] text-equine-inkMuted">From
          <input type="date" className="input block" required value={period.start_date} onChange={(e) => setPeriod({ ...period, start_date: e.target.value })} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">To
          <input type="date" className="input block" required value={period.end_date} onChange={(e) => setPeriod({ ...period, end_date: e.target.value })} />
        </label>
        <button type="submit" className="btn-primary">Compute hours</button>
      </form>
      {summary && (
        <div data-testid="payroll-summary">
          <div className="text-[13px] text-equine-ink font-medium mb-1" data-testid="payroll-estimate-label">{summary.estimate_label}</div>
          <div className="text-[12px] text-equine-inkMuted mb-2">
            Whole workweeks {summary.weeks_cover.start_date} to {summary.weeks_cover.end_date} ({summary.timezone}).
          </div>
          {summary.weeks.length === 0 ? <div className="text-[13px] text-equine-inkMuted">No time entries in these weeks.</div> : (
            <table className="w-full text-[13px]">
              <thead><tr className="text-left text-equine-inkMuted">
                <th>Person</th><th>Week of</th><th>Regular (estimate)</th><th>Overtime (estimate)</th><th>Recorded minutes</th><th>Not counted</th>
              </tr></thead>
              <tbody>
                {summary.weeks.map((w) => (
                  <tr key={`${w.staff_user_id}:${w.week_start}`} data-testid={`payroll-week-${w.staff_user_id}-${w.week_start}`}>
                    <td>{w.staff_name || w.staff_user_id}</td><td>{w.week_start}</td>
                    <td>{w.regular_hours.toFixed(2)}</td><td>{w.overtime_hours.toFixed(2)}</td><td>{w.recorded_minutes.toFixed(0)}</td>
                    <td>{w.entries_open + w.entries_needing_review > 0
                      ? `${w.entries_open} open, ${w.entries_needing_review} need review` : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {summary.entries_unreadable_clock_in > 0 && (
            <div className="text-[12px] text-equine-clay mt-2">{summary.entries_unreadable_clock_in} time entries, from any date, have a clock-in that cannot be read, so their week is unknown and they are not counted. Review them in the list below.</div>
          )}
          {summary.entries_unattributed > 0 && (
            <div className="text-[12px] text-equine-clay mt-2">{summary.entries_unattributed} entries name no staff member and are not counted.</div>
          )}
          <div className="text-[12px] text-equine-inkMuted mt-2">{summary.basis_note}</div>
        </div>
      )}
      <div className="text-[12px] text-equine-inkMuted mt-2">{Object.values(caps.unavailable || {}).join(" ")}</div>
    </Card>
  );
}
