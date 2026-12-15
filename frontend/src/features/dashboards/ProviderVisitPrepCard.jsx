import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api, fmtDate, fmtDateTime } from "../../lib/api";
import { Card } from "../../components/Primitives";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import useProviderRecipients, { nameable, personLabel } from "./useProviderRecipients";

// FF-26-R004, the provider's side: reusable "Before the visit" templates, applied to a shared horse and a day
// (routes/provider_visit_prep.py). Only where the plan grants client notes, the capability those routes require: a
// refused capability is recorded, so nothing is asked for without it. Nothing shows until the server answers: where
// the switch is off it answers 404, and a first read that fails for another reason cannot tell, so it shows nothing.
// Tasks are assigned from the people provider messaging lists for the horse, which needs the messaging capability.
const TEMPLATES = "/service-provider/visit-prep/templates";
const LISTS = "/service-provider/visit-prep";
const MAX_ITEMS = 25;
const KIND_LABEL = { task: "A task for someone at the barn", readiness: "A question about the horse",
  reminder: "A reminder (information only)" };
const OUTCOME = { done: "Done", not_done: "Not done", not_needed: "Not needed" };
const ANSWER = { yes: "Yes", no: "No", unknown: "Unknown" };
const GONE = new Set([401, 403, 404]);
// Said when a save gets no answer. A new read of the card is started then, and nothing is said of it here: if it
// fails, the card says so itself.
const LOST = "No answer came back, so this may have been saved. Check whether it was before saving again.";
const detailText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};
// A server error with no words of the app's (the server's own 500, a gateway's page) does not say whether the write
// landed, so, like no answer at all, it is not known whether it was saved. The card is read again then too.
const ERRORED = "An error came back, so this may have been saved. Check whether it was before saving again.";
const unsure = (err) => !err?.response || (err.response.status >= 500 && !detailText(err, ""));

export default function ProviderVisitPrepCard({ granted, messagingGranted, horses }) {
  return granted ? <VisitPrep messagingGranted={Boolean(messagingGranted)} horses={horses || []} /> : null;
}

function VisitPrep({ messagingGranted, horses }) {
  const [templates, setTemplates] = useState(null);
  const [lists, setLists] = useState([]);
  const [stale, setStale] = useState(false);
  const { capture, requestConfig } = useOperationalContext(() => { setTemplates(null); setLists([]); setStale(false); });
  const latest = useRef(0);
  const load = useCallback(async () => {
    const mine = ++latest.current;
    const current = capture();
    try {
      const [own, applied] = await Promise.all([api.get(TEMPLATES, requestConfig), api.get(LISTS, requestConfig)]);
      if (!current() || mine !== latest.current) return;
      if (!Array.isArray(own.data?.items) || !Array.isArray(applied.data?.items)) { setStale(true); return; }
      setTemplates(own.data.items); setLists(applied.data.items); setStale(false);
    } catch (err) {
      if (!current() || mine !== latest.current) return;
      if (GONE.has(err?.response?.status)) { setTemplates(null); setLists([]); } else setStale(true);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  const recipients = useProviderRecipients(messagingGranted, capture, requestConfig);
  const scope = { capture, requestConfig };

  if (templates === null) return null;
  return (
    <Card hover={false} className="mb-10" data-testid="provider-visit-prep">
      <h2 className="font-display text-2xl text-equine-ink">Before the visit</h2>
      <p className="text-[12.5px] text-equine-inkMuted mt-1">
        Reusable lists of what you would like ready when you visit. Applied to a shared horse and a day, a list shows on
        the horse for its owner, an active leasee (who only reads it), its trainer and barn staff with health access: each
        task is recorded by the person you assign it to, and your questions are answered by the horse's owner or trainer
        or the barn's admin and managers, never by a minor. Nobody is notified, and it never changes the barn's care tasks.
      </p>
      {stale ? (
        <p role="status" className="text-[12.5px] text-equine-inkMuted mt-2" data-testid="provider-visit-prep-stale">
          This may be out of date: it could not be read again.
        </p>
      ) : null}
      <TemplateForm scope={scope} onSaved={(row) => setTemplates((now) => [row, ...(now || [])])} onLost={load} />
      <ApplyForm scope={scope} templates={templates} horses={horses} messagingGranted={messagingGranted}
        recipients={recipients} onApplied={(row) => setLists((now) => [row, ...now])} onLost={load} />
      <h3 className="text-equine-ink text-[15px] mt-6">Applied</h3>
      {lists.length === 0 ? (
        <p className="text-[13px] text-equine-inkMuted mt-1" data-testid="provider-visit-prep-none">No visit prep applied yet.</p>
      ) : (
        <ul className="mt-2 grid gap-3">
          {lists.map((list) => (
            <li key={list.id} className="rounded-lg border border-equine-hairline p-3" data-testid={`provider-visit-prep-list-${list.id}`}>
              <div className="text-equine-ink">{list.horse_name || "A horse"} · for {fmtDate(list.day)}</div>
              <div className="text-[12.5px] text-equine-inkMuted">{list.template_name}</div>
              <ul className="mt-1 text-[12.5px] text-equine-inkMuted grid gap-0.5">
                {(list.tasks || []).map((item) => (
                  <li key={item.key} data-testid={`provider-visit-prep-item-${list.id}-${item.key}`}>
                    <span className="text-equine-ink">{item.label}</span> · Task ·{" "}
                    {OUTCOME[item.outcome] ? `${OUTCOME[item.outcome]}, recorded ${fmtDateTime(item.recorded_at)}` : "Not recorded yet"}
                    {item.note ? ` · “${item.note}”` : ""}
                  </li>
                ))}
                {(list.readiness || []).map((item) => (
                  <li key={item.key} data-testid={`provider-visit-prep-item-${list.id}-${item.key}`}>
                    <span className="text-equine-ink">{item.label}</span> · Question ·{" "}
                    {ANSWER[item.answer] ? `${ANSWER[item.answer]}, answered ${fmtDateTime(item.recorded_at)}` : "Not answered yet"}
                    {item.note ? ` · “${item.note}”` : ""}
                  </li>
                ))}
                {(list.reminders || []).map((item) => (
                  <li key={item.key} data-testid={`provider-visit-prep-item-${list.id}-${item.key}`}>
                    <span className="text-equine-ink">{item.label}</span> · Reminder
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function TemplateForm({ scope, onSaved, onLost }) {
  const [name, setName] = useState("");
  const [items, setItems] = useState([{ label: "", kind: "task" }]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const ready = name.trim() && items.length >= 1 && items.every((item) => item.label.trim());
  const change = (index, field) => (event) => {
    const value = event.target.value;
    setItems((now) => now.map((item, i) => (i === index ? { ...item, [field]: value } : item)));
  };
  const save = async (event) => {
    event.preventDefault();
    if (!ready || busy) return;
    const current = scope.capture();
    setBusy(true); setError(null);
    try {
      const { data } = await api.post(TEMPLATES, { name: name.trim(),
        items: items.map((item) => ({ label: item.label.trim(), kind: item.kind })) }, scope.requestConfig);
      if (!current()) return;
      onSaved(data);
      setName(""); setItems([{ label: "", kind: "task" }]);
      toast.success("Template saved.");
    } catch (err) {
      if (!current()) return;
      if (unsure(err)) { setError(err?.response ? ERRORED : LOST); onLost(); }
      else setError(detailText(err, "The template could not be saved. Check it and try again."));
    } finally {
      if (current()) setBusy(false);
    }
  };
  return (
    <form onSubmit={save} className="mt-5 grid gap-2" data-testid="provider-visit-prep-template-form">
      <h3 className="text-equine-ink text-[15px]">New template</h3>
      <label className="text-[12.5px] text-equine-inkMuted">
        Template name
        <input className="input w-full mt-1" maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      {items.map((item, index) => (
        <div key={index} className="grid gap-2 sm:grid-cols-[1fr_auto_auto] items-end" data-testid={`provider-visit-prep-template-item-${index}`}>
          <label className="text-[12.5px] text-equine-inkMuted">
            Item {index + 1}
            <input className="input w-full mt-1" maxLength={200} value={item.label} onChange={change(index, "label")} />
          </label>
          <label className="text-[12.5px] text-equine-inkMuted">
            Kind of item
            <select className="input w-full mt-1" value={item.kind} onChange={change(index, "kind")}>
              {Object.entries(KIND_LABEL).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select>
          </label>
          <button type="button" className="btn-secondary text-[12px]" disabled={items.length === 1} aria-label={`Remove item ${index + 1}`}
            onClick={() => setItems((now) => now.filter((_, i) => i !== index))}>Remove</button>
        </div>
      ))}
      <p className="text-[12px] text-equine-inkMuted">
        A medicine belongs in a reminder: nothing here prepares or records a dose. Up to {MAX_ITEMS} items.
      </p>
      {error ? <p role="alert" className="text-[12.5px] text-equine-ink" data-testid="provider-visit-prep-template-error">{error}</p> : null}
      <div className="flex gap-2 flex-wrap">
        <button type="button" className="btn-secondary text-[12px]" disabled={items.length >= MAX_ITEMS}
          onClick={() => setItems((now) => [...now, { label: "", kind: "task" }])}>Add an item</button>
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready || busy} data-testid="provider-visit-prep-template-save">
          {busy ? "Saving…" : "Save template"}
        </button>
      </div>
    </form>
  );
}

function ApplyForm({ scope, templates, horses, messagingGranted, recipients, onApplied, onLost }) {
  const [templateId, setTemplateId] = useState("");
  const [horseId, setHorseId] = useState("");
  const [day, setDay] = useState("");
  const [assignments, setAssignments] = useState({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const template = templates.find((row) => row.id === templateId) || null;
  const tasks = (template?.items || []).filter((item) => item.kind === "task");
  const people = recipients.byHorse[horseId];
  const choices = Array.isArray(people) ? people.filter(nameable) : null;
  const readPeople = (nextHorse, nextTemplate) => {
    const hasTasks = (nextTemplate?.items || []).some((item) => item.kind === "task");
    if (nextHorse && hasTasks) recipients.read(nextHorse);
  };
  const ready = Boolean(template && horseId && /^\d{4}-\d{2}-\d{2}$/.test(day)
    && tasks.every((task) => choices?.some((person) => person.user_id === assignments[task.key])));
  const apply = async (event) => {
    event.preventDefault();
    if (!ready || busy) return;
    const current = scope.capture();
    setBusy(true); setError(null);
    try {
      const { data } = await api.post(LISTS, { template_id: templateId, horse_id: horseId, day,
        assignments: Object.fromEntries(tasks.map((task) => [task.key, assignments[task.key]])) }, scope.requestConfig);
      if (!current()) return;
      onApplied(data);
      setHorseId(""); setDay(""); setAssignments({});
      toast.success(`Visit prep added for ${data?.horse_name || "the horse"}.`);
    } catch (err) {
      if (!current()) return;
      if (unsure(err)) { setError(err?.response ? ERRORED : LOST); onLost(); }
      else setError(detailText(err, "The visit prep could not be added. Check it and try again."));
    } finally {
      if (current()) setBusy(false);
    }
  };
  if (!templates.length) {
    return <p className="text-[13px] text-equine-inkMuted mt-5" data-testid="provider-visit-prep-no-templates">Save a template to apply it to a horse.</p>;
  }
  return (
    <form onSubmit={apply} className="mt-6 grid gap-2" data-testid="provider-visit-prep-apply-form">
      <h3 className="text-equine-ink text-[15px]">Apply a template</h3>
      <div className="grid gap-2 sm:grid-cols-3">
        <label className="text-[12.5px] text-equine-inkMuted">
          Template
          <select className="input w-full mt-1" value={templateId} onChange={(e) => {
            const next = templates.find((row) => row.id === e.target.value) || null;
            setTemplateId(e.target.value); setAssignments({}); readPeople(horseId, next);
          }}>
            <option value="">Choose a template</option>
            {templates.map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}
          </select>
        </label>
        <label className="text-[12.5px] text-equine-inkMuted">
          Horse
          <select className="input w-full mt-1" value={horseId} onChange={(e) => {
            setHorseId(e.target.value); setAssignments({}); readPeople(e.target.value, template);
          }}>
            <option value="">Choose a shared horse</option>
            {horses.map((horse) => <option key={horse.id} value={horse.id}>{horse.name || "A horse"}</option>)}
          </select>
        </label>
        <label className="text-[12.5px] text-equine-inkMuted">
          Day of the visit
          <input type="date" className="input w-full mt-1" value={day} onChange={(e) => setDay(e.target.value)} />
        </label>
      </div>
      {tasks.length && horseId ? (
        !messagingGranted ? (
          <p className="text-[12.5px] text-equine-inkMuted" data-testid="provider-visit-prep-no-messaging">
            This template has tasks. The people a task can be assigned to are listed through provider messaging, which your
            plan does not include now, so it cannot be applied here.
          </p>
        ) : people === "failed" ? (
          <p className="text-[12.5px] text-equine-inkMuted" data-testid="provider-visit-prep-people-failed">
            The people this horse's tasks can be assigned to could not be read.{" "}
            <button type="button" className="underline" onClick={() => recipients.read(horseId, true)}>Try again</button>
          </p>
        ) : !choices ? (
          <p className="text-[12.5px] text-equine-inkMuted">Reading who can be assigned…</p>
        ) : choices.length === 0 ? (
          <p className="text-[12.5px] text-equine-inkMuted" data-testid="provider-visit-prep-nobody">
            Nobody connected to this horse can be assigned a task, so this template cannot be applied to it.
          </p>
        ) : tasks.map((task) => (
          <label key={task.key} className="text-[12.5px] text-equine-inkMuted">
            Who records “{task.label}”
            <select className="input w-full mt-1" value={assignments[task.key] || ""} data-testid={`provider-visit-prep-assign-${task.key}`}
              onChange={(e) => { const value = e.target.value; setAssignments((now) => ({ ...now, [task.key]: value })); }}>
              <option value="">Choose a person</option>
              {choices.map((person) => <option key={person.user_id} value={person.user_id}>{personLabel(person)}</option>)}
            </select>
          </label>
        ))
      ) : null}
      {error ? <p role="alert" className="text-[12.5px] text-equine-ink" data-testid="provider-visit-prep-apply-error">{error}</p> : null}
      <div>
        <button type="submit" className="btn-primary text-[12px]" disabled={!ready || busy} data-testid="provider-visit-prep-apply">
          {busy ? "Adding…" : "Add visit prep"}
        </button>
      </div>
    </form>
  );
}
