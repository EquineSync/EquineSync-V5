import React, { useCallback, useLayoutEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { api } from "../lib/api";
import { eventCents, eventDollars, eventMoney } from "../lib/eventMoney";
import { newOperationId } from "../lib/providerVisits";
import { allocationReceiptLabels, allocationRiderLabels, cleanName } from "../lib/eventRiderLabels";
import { Card } from "./Primitives";

const labels = { days: "Inclusive days", fixed: "Fixed amounts", percentages: "Percentages" };
const approveLabels = { days: "Approve Days Split", fixed: "Approve Fixed Split", percentages: "Approve Percentages Split" };
const cents = n => Number.isSafeInteger(n) && n >= 0;
const text = value => typeof value === "string" && value.length > 0;
const validDate = value => text(value) && Number.isFinite(Date.parse(value));
const basisPoints = value => /^\d+(?:\.\d{1,2})?$/.test(value) ? eventCents(value) : null;

// FF-36-R002: how the cents left over were given, in the words of the rule the split records. A split approved before
// largest remainder keeps "floor_then_rider_id" and its own words.
const REMAINDER_WORDS = {
  largest_remainder_then_rider_id: "Remaining cent per rider, largest fraction of a cent first, then stable rider ID order",
  floor_then_rider_id: "Remaining cent per rider in stable rider ID order",
};

function validSplit(split) {
  if (!split || !Object.hasOwn(labels, split.method) || split.currency !== "USD" ||
      !text(split.line_id) || !text(split.label) || !text(split.preview_version) || !cents(split.total_cents) ||
      !Array.isArray(split.rows) || !split.rows.length || !Array.isArray(split.remainder_recipients)) return false;
  const ids = new Set();
  for (const row of split.rows) {
    if (!text(row?.rider_id) || ids.has(row.rider_id) || !cents(row.cents)) return false;
    ids.add(row.rider_id);
    const input = split.inputs?.[row.rider_id];
    if (!input || (split.method === "days" && !(validDate(input.start_date) && validDate(input.end_date))) ||
        (split.method === "fixed" && !cents(input.cents)) ||
        (split.method === "percentages" && !cents(input.basis_points))) return false;
  }
  return split.rows.reduce((sum, row) => sum + row.cents, 0) === split.total_cents &&
    split.remainder_recipients.every(id => ids.has(id));
}

function sameDraft(split, body) {
  return validSplit(split) && ["line_id", "label", "currency", "total_cents", "method", "prior_allocation_id"].every(
    key => split[key] === body[key]) && split.rows.length === Object.keys(body.inputs).length &&
    split.rows.every(({ rider_id }) => body.inputs[rider_id] && Object.entries(body.inputs[rider_id]).every(
      ([field, value]) => split.inputs[rider_id][field] === value));
}

function receiptFor(receipt, eventId) {
  return validSplit(receipt) && receipt.event_id === eventId && text(receipt.id) &&
    Number.isInteger(receipt.version) && receipt.version > 0 && validDate(receipt.approved_at);
}

function inputLabel(method, input) {
  if (method === "fixed") return eventMoney(input.cents);
  if (method === "percentages") return (input.basis_points / 100) + "%";
  const days = 1 + (Date.parse(input.end_date) - Date.parse(input.start_date)) / 86400000;
  return input.start_date + " to " + input.end_date + " · " + days + (days === 1 ? " day" : " days");
}

function SplitTable({ split, withdrawals = [], unknown = [], parties, contributing = [], returned = [] }) {
  const names = allocationRiderLabels(split.rows);
  const entered = new Map((parties || []).filter(p => p.entry_ids).map(p => [p.rider_id, new Set(p.entry_ids)]));
  const facts = new Map(withdrawals.map(fact => [fact.rider_id, fact]));
  const originalExits = new Map();
  for (const entry of contributing) {
    if (!originalExits.has(entry.rider_id)) originalExits.set(entry.rider_id, []);
    originalExits.get(entry.rider_id).push(entry);
  }
  return <>
    <p>{split.label}</p><p>{labels[split.method]}</p>
    <table><thead><tr><th>Rider</th><th>Input</th><th>Share (USD)</th></tr></thead>
      <tbody>{split.rows.map(row => {
        const fact = facts.get(row.rider_id);
        const term = fact?.accepted_term;
        const originalCount = row.entries?.length;
        const stillEntered = entered.has(row.rider_id) && originalCount
          ? row.entries.filter(entry => entered.get(row.rider_id).has(entry.id)).length : null;
        return <tr key={row.rider_id}><th scope="row">{cleanName(row.rider_name) ? row.rider_name : "Rider"} <span className="text-sm">({row.rider_id})</span></th>
          <td>{inputLabel(split.method, split.inputs[row.rider_id])}</td>
          <td>{eventMoney(row.cents)}
            {unknown.includes(row.rider_id) && <p>Participation history unavailable</p>}
            {!fact && !unknown.includes(row.rider_id) && stillEntered > 0 && stillEntered < originalCount &&
              <p>{stillEntered} of {originalCount} original entries entered when event costs were loaded.</p>}
            {originalExits.get(row.rider_id)?.map(entry => <p key={entry.entry_id}>
              Original entry {entry.entry_id} (v{entry.entry_version}) withdrawn <time dateTime={entry.withdrawn_at}>{entry.withdrawn_at}</time>
            </p>)}
            {originalExits.has(row.rider_id) && !fact && !unknown.includes(row.rider_id) && <p>Still entered in the event</p>}
            {fact && <p>{returned.includes(row.rider_id) ? "Entered again after withdrawal" : "Withdrawn"} · {fact.status === "unresolved" ? "Withdrawal treatment unresolved"
              : fact.status + " under accepted terms"}</p>}
            {fact?.withdrawn_at && <p>First event exit after approval · {fact.joint_entries
              ? fact.joint_entries.map(e => e.entry_id + " (v" + e.entry_version + ")").join(", ")
              : fact.entry_id + " (v" + fact.entry_version + ")"} · <time dateTime={fact.withdrawn_at}>
              {fact.withdrawn_at}</time></p>}
            {term && <p>Term {term.id} · v{term.term_version} · accepted <time dateTime={term.accepted_at}>{term.accepted_at}</time></p>}
          </td></tr>;
      })}</tbody></table>
    {split.remainder_recipients.length > 0 && <p>{REMAINDER_WORDS[split.rounding_rule] || "Remaining cent per rider"} · {
      split.remainder_recipients.map(id => names.get(id)).join(", ")}</p>}
    <p>Total · {eventMoney(split.total_cents)}</p>
  </>;
}

function formFor(parties, receipt) {
  const fields = Object.fromEntries(parties.map(({ rider_id }) => {
    const input = receipt?.inputs[rider_id];
    return [rider_id, {
      start_date: input?.start_date || "", end_date: input?.end_date || "",
      amount: cents(input?.cents) ? eventDollars(input.cents) : "",
      percentage: cents(input?.basis_points) ? String(input.basis_points / 100) : "",
    }];
  }));
  return { line_id: receipt?.line_id || newOperationId(), prior_allocation_id: receipt?.id || null,
    label: receipt?.label || "", dollars: receipt ? eventDollars(receipt.total_cents) : "",
    method: receipt?.method || "days", fields };
}

function previewBody(form) {
  const inputs = {};
  for (const [rid, input] of Object.entries(form.fields)) {
    if (form.method === "days") inputs[rid] = { start_date: input.start_date, end_date: input.end_date };
    else if (form.method === "fixed") inputs[rid] = { cents: eventCents(input.amount) };
    else inputs[rid] = { basis_points: basisPoints(input.percentage) };
  }
  return { line_id: form.line_id, label: form.label.trim(), currency: "USD", total_cents: eventCents(form.dollars),
    method: form.method, inputs, prior_allocation_id: form.prior_allocation_id };
}

export default function SharedAllocation({ event, data, scope }) {
  const base = "/training-events/" + encodeURIComponent(event.id) + "/shared-allocations";
  const { search } = useLocation();
  const linked = new URLSearchParams(search).get("allocation");
  const { capture, lock, requestConfig } = scope;
  const [added, setAdded] = useState([]);
  const [form, setForm] = useState(null);
  const [shown, setShown] = useState(null);
  const [view, setView] = useState(null);
  const [retry, setRetry] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState(false);
  const request = useRef(0);
  const working = useRef(false);
  const invalidateRequest = useCallback(() => { request.current++; }, []);

  const saved = [...added, ...data.shared_allocations.filter(row => !added.some(extra => extra.id === row.id))];
  const receiptLabels = allocationReceiptLabels(saved);
  // Older event detail responses also have a staff roster. The API verifies
  // the complete entered roster again for every preview and approval.
  const parties = data.shared_allocation_parties === undefined
    ? Array.from(new Map(event.entries.filter(e => e.state === "entered").map(e => [e.rider_id, e])).values())
    : data.shared_allocation_parties;

  function reset() {
    invalidateRequest();
    working.current = false;
    setBusy(false); setMessage(""); setShown(null); setRetry(null); setView(null); setForm(null);
  }

  async function perform(operation, success, onUncertain) {
    if (working.current || scope.locked || refused) return;
    working.current = true;
    const generation = ++request.current;
    const current = capture();
    const live = () => generation === request.current && current();
    setBusy(true); setMessage("");
    try {
      const { data: result } = await operation();
      if (live()) success(result);
    } catch (error) {
      if (!live()) return;
      const status = error.response?.status;
      if (status === 401) { lock(); return; }
      if (status === 403 || status === 404) {
        reset(); setAdded([]); setRefused(true); return;
      }
      if (onUncertain && (!status || status === 408 || status >= 500)) {
        onUncertain(); setMessage("Approval could not be confirmed. Retry the same approval.");
      } else {
        setShown(null); setRetry(null);
        const detail = error.response?.data?.detail;
        setMessage((typeof detail === "string" ? detail : detail?.message) || "The split could not be confirmed. Please try again.");
      }
    } finally {
      if (live()) { working.current = false; setBusy(false); }
    }
  }

  function open(id) {
    reset();
    perform(() => api.get(base + "/" + encodeURIComponent(id), requestConfig), answer => {
      if (!receiptFor(answer?.receipt, event.id) || answer.receipt.id !== id || !Array.isArray(answer.withdrawals))
        throw Error("Unconfirmed allocation");
      setView(answer);
    });
  }

  useLayoutEffect(() => {
    reset();
    if (linked && data.shared_allocations.some(item => item.id === linked)) open(linked);
    return invalidateRequest;
    // A navigation or authority change remounts this panel. Open a deep link once.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [linked, invalidateRequest]);

  function edit(next) {
    setForm(next); setShown(null); setMessage(""); setRetry(null);
  }
  function updateParty(rid, field, value) {
    edit({ ...form, fields: { ...form.fields, [rid]: { ...form.fields[rid], [field]: value } } });
  }
  function calculate(e) {
    e.preventDefault();
    const body = previewBody(form);
    setShown(null);
    if (body.total_cents === null || Object.values(body.inputs).some(i => Object.values(i).includes(null))) {
      setMessage("Enter whole cents and percentages with at most two decimal places."); return;
    }
    perform(() => api.post(base + "/preview", body, requestConfig), result => {
      if (!sameDraft(result, body) || (result.event_id !== undefined && result.event_id !== event.id))
        throw Error("Unconfirmed preview");
      setShown({ split: result, body });
    });
  }
  function approve() {
    const command = retry || { ...shown.body, preview_version: shown.split.preview_version, request_id: newOperationId() };
    perform(() => api.post(base + "/approve", command, requestConfig), receipt => {
      if (!receiptFor(receipt, event.id) || !sameDraft(receipt, command) || receipt.request_id !== command.request_id ||
          receipt.preview_version !== command.preview_version) throw Error("Unconfirmed approval");
      setAdded(rows => [{ id: receipt.id, label: receipt.label, version: receipt.version }, ...rows.filter(x => x.id !== receipt.id)]);
      setRetry(null); setForm(null); setShown(null); setView({ receipt, withdrawals: [] });
    }, () => setRetry(command));
  }

  if (refused) return <p role="status">Shared allocations are unavailable.</p>;
  const names = allocationRiderLabels(parties || []);
  const canPlan = event.status !== "cancelled" && parties?.length > 0;
  return <Card>
    <h2>Shared allocations</h2>
    {message && <p role="status">{message} {!retry && <a className="underline" href={"/training-events/" +
      encodeURIComponent(event.id) + "/costs"}>Reload event costs</a>}</p>}
    <fieldset disabled={busy} className="space-y-3">
      {!form && canPlan && <button type="button" className="btn-secondary" onClick={() => {
        reset(); setForm(formFor(parties));
      }}>Preview Shared Allocation</button>}
      {parties === null && <p>A complete split is unavailable for a roster over 5,000 entries.</p>}
      {!form && saved.map(row => {
        const label = receiptLabels.get(row.id);
        return <div key={row.id} role="group" aria-label={label.label} className="flex gap-2">
          <span id={"split-label-" + row.id}>{label.name}</span><button type="button" className="btn-secondary"
            aria-describedby={"split-label-" + row.id} onClick={() => open(row.id)}>
            Open Approved v{row.version}{label.suffix}</button>
        </div>;
      })}
      {form && <form onSubmit={calculate} className="space-y-3">
        <fieldset disabled={Boolean(retry)} className="space-y-2">
          <legend>{form.prior_allocation_id ? "Revise shared allocation" : "New shared allocation"}</legend>
          <label>Line label<input value={form.label} maxLength={120} required onChange={e => edit({ ...form, label: e.target.value })} /></label>
          <label>Amount in dollars<input inputMode="decimal" required value={form.dollars} onChange={e => edit({ ...form, dollars: e.target.value })} /></label>
          <label>Split method<select value={form.method} onChange={e => edit({ ...form, method: e.target.value })}>
            {Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
          {parties.map(party => {
            const rid = party.rider_id, name = names.get(rid);
            const field = (key, title, type) => <label>{name} {title}<input type={type} required
              inputMode={type === "text" ? "decimal" : undefined}
              min={type === "date" ? event.start_date : undefined} max={type === "date" ? event.end_date : undefined}
              value={form.fields[rid][key]} onChange={e => updateParty(rid, key, e.target.value)} /></label>;
            return <fieldset key={rid}><legend>{name}</legend>{form.method === "days"
              ? <>{field("start_date", "start date", "date")}{field("end_date", "end date", "date")}</>
              : form.method === "fixed" ? field("amount", "fixed amount", "text") : field("percentage", "percentage", "text")}
            </fieldset>;
          })}
          <button className="btn-secondary" type="submit">Calculate Preview</button>
          <button type="button" onClick={reset}>Close Preview</button>
        </fieldset>
      </form>}
      {shown && <section aria-label="Shared allocation preview">
        <h3>Shared allocation preview</h3><SplitTable split={shown.split} />
        <p>Planning only · Preview reference {shown.split.preview_version.slice(0, 12)}</p>
        <button className="btn-primary" type="button" onClick={approve}>{retry ? "Retry Approval" :
          approveLabels[shown.split.method]}</button>
      </section>}
      {view && <section aria-label={"Approved v" + view.receipt.version}>
        <h3>Approved v{view.receipt.version}</h3><SplitTable split={view.receipt} withdrawals={view.withdrawals}
          unknown={view.unavailable_entry_history} parties={parties} contributing={view.contributing_entry_withdrawals}
          returned={view.entered_again} />
        <p>Approved by {view.receipt.approved_by_name || "Trainer"} · <time dateTime={view.receipt.approved_at}>
          {new Date(view.receipt.approved_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}</time></p>
        {view.receipt.prior_allocation_id && <button type="button" className="btn-secondary"
          onClick={() => open(view.receipt.prior_allocation_id)}>View Previous Version</button>}
        {canPlan && <button type="button" className="btn-secondary" onClick={() => {
          reset(); setForm(formFor(parties, view.receipt));
        }}>Revise This Split</button>}
      </section>}
    </fieldset>
  </Card>;
}
