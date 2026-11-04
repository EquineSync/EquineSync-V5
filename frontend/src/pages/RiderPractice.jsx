import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { Card, PageHeader } from "../components/Primitives";
import { dayLabel, errorText, useRequestIds } from "../lib/riderAssessments";

// FF-16-R002/R006: barn management and a rider's trainer keep the rider's practice list here: add, edit, reorder and
// archive items, and reply to what the family reports. The server decides who may keep which rider's list. A reply
// goes to the family only when the person ticks the box, each time.
const TEXT_LIMIT = 1000;
const input = "block mt-1 w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory text-[13px] min-h-[40px]";
const CHANGED = new Set(["item_changed", "response_changed", "no_change"]);

export default function RiderPractice() {
  const [unavailable, setUnavailable] = useState(false);
  const [riders, setRiders] = useState(null);
  const [riderId, setRiderId] = useState("");
  const [view, setView] = useState(null);
  const [viewError, setViewError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const latest = useRef(0);
  const selected = useRef("");
  const { capture, requestConfig, locked } = useOperationalContext(() => { setView(null); setRiders(null); });

  useEffect(() => {
    let mounted = true;
    const context = capture();
    const current = () => mounted && context();
    if (locked || !current()) return undefined;
    setLoadError("");
    api.get("/practice/available", requestConfig).catch((err) => { if (current() && err?.response?.status === 404) setUnavailable(true); });
    api.get("/riders", requestConfig).then(({ data }) => { if (current()) setRiders(Array.isArray(data) ? data : []); })
      .catch(() => { if (current()) setLoadError("Riders could not be loaded."); });
    return () => { mounted = false; };
  }, [capture, requestConfig, locked, attempt]);

  // Only the latest request lands, and only for the rider selected now. A reload keeps what is on screen.
  const load = useCallback((id, { reload = false } = {}) => {
    if (reload && id !== selected.current) return Promise.resolve();
    const seq = ++latest.current;
    const mine = () => seq === latest.current && id === selected.current;
    if (!reload) setView(null);
    setViewError("");
    if (!id) return Promise.resolve();
    return api.get(`/riders/${encodeURIComponent(id)}/practice`, requestConfig).then(({ data }) => {
      if (!mine()) return;
      if (data?.rider_id !== id || !Array.isArray(data?.items) || !Array.isArray(data?.self_reports)) throw new Error("Unavailable");
      setView(data);
    }).catch((err) => {
      if (!mine()) return;
      if (!reload || err?.response?.status === 403) setView(null); // a transient reload failure keeps the list, with the error beside it
      setViewError(err?.response?.status === 403 ? "You do not keep this rider's practice list." : errorText(err, "This practice list could not be loaded."));
    });
  }, [requestConfig]);

  if (locked) return <p role="status">Practice lists are locked. Reopen after signing in.</p>;
  if (unavailable) return <p role="status" data-testid="rider-practice-unavailable">Practice lists are not available.</p>;
  return <div data-testid="rider-practice-page">
    <PageHeader eyebrow="Program" title="Practice lists" subtitle="Keep a rider's work-on list between lessons, and reply to what the family reports." />
    {loadError && <p role="alert">{loadError} <button type="button" className="btn-secondary" onClick={() => setAttempt((n) => n + 1)}>Try again</button></p>}
    {!riders ? !loadError && <p role="status">Loading riders…</p> : <>
      <label className="block text-[12px] text-equine-inkMuted mb-5 max-w-md">Rider
        <select className={input} value={riderId} data-testid="rider-practice-rider" onChange={(e) => { selected.current = e.target.value; setRiderId(e.target.value); load(e.target.value); }}>
          <option value="">Choose a rider</option>
          {riders.map((r) => <option key={r.id} value={r.id}>{r.full_name}</option>)}
        </select>
      </label>
      {viewError && <p role="alert">{viewError}</p>}
      {view && <List key={riderId} view={view} riderId={riderId} reload={() => load(riderId, { reload: true })} requestConfig={requestConfig} />}
    </>}
  </div>;
}

function List({ view, riderId, reload, requestConfig }) {
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const ids = useRequestIds();
  const active = view.items.filter((item) => item.status === "active");
  const archived = view.items.filter((item) => item.status !== "active");
  const reportsFor = (item) => view.self_reports.filter((report) => report.item_id === item.id);

  // A refusal that means the screen is out of date reads the list again and says so; any other leaves it as it is.
  const change = async (item, patch, done) => {
    if (busy) return false;
    setBusy(true);
    setNotice("");
    try {
      const body = { version: item.version, ...patch };
      await api.patch(`/practice-items/${encodeURIComponent(item.id)}`, { request_id: ids.idFor([item.id, body]), ...body }, requestConfig);
      ids.reset();
      if (done) setNotice(done);
      await reload();
      return true;
    } catch (err) {
      ids.reset();
      setNotice(errorText(err, "This change could not be saved."));
      if (CHANGED.has(err?.response?.data?.detail?.code)) await reload();
      return false;
    } finally {
      setBusy(false);
    }
  };

  // Each item's order is its own, so a move is two saves. If the second fails the list is read again, and shows what stuck.
  const move = async (item, other) => {
    if (await change(item, { order: other.order })) await change(other, { order: item.order });
  };

  return <div className="space-y-5">
    <AddItem riderId={riderId} onSaved={reload} requestConfig={requestConfig} />
    <Card>
      <h2 className="font-display text-2xl text-equine-ivory">On the list</h2>
      {notice && <p role="status" className="mt-2 text-[13px]">{notice}</p>}
      {active.length === 0 ? <p className="mt-2 text-[13px]">No practice items are on the list.</p> : <ul className="mt-2 space-y-4">
        {active.map((item, i) => <li key={item.id} className="border border-equine-graphite/60 rounded-xl p-3" data-testid={`practice-item-${item.id}`}>
          <Item item={item} reports={reportsFor(item)} busy={busy} change={change} reload={reload} setNotice={setNotice} requestConfig={requestConfig} />
          <div className="flex flex-wrap gap-2 mt-2">
            <button type="button" className="btn-secondary" disabled={busy || i === 0} onClick={() => move(item, active[i - 1])}>Move up</button>
            <button type="button" className="btn-secondary" disabled={busy || i === active.length - 1} onClick={() => move(item, active[i + 1])}>Move down</button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => change(item, { status: "archived" }, "Archived. The family no longer sees this item.")}>Archive</button>
          </div>
        </li>)}
      </ul>}
    </Card>
    {archived.length > 0 && <Card>
      <h2 className="font-display text-2xl text-equine-ivory">Archived</h2>
      <p className="mt-1 text-[12px] text-equine-inkMuted">The family doesn't see these items.</p>
      <ul className="mt-2 space-y-4">
        {archived.map((item) => <li key={item.id} className="border border-equine-graphite/60 rounded-xl p-3" data-testid={`practice-item-${item.id}`}>
          <Item item={item} reports={reportsFor(item)} busy={busy} change={change} reload={reload} setNotice={setNotice} requestConfig={requestConfig} />
          <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => change(item, { status: "active" }, "Back on the list.")}>Restore</button>
        </li>)}
      </ul>
    </Card>}
    {(view.observed_lessons || []).length > 0 && <Card>
      <h2 className="font-display text-2xl text-equine-ivory">Lessons recorded as completed</h2>
      <ul className="mt-2 text-[13px] list-disc pl-5">{view.observed_lessons.map((lesson) => <li key={lesson.id}>
        {dayLabel(String(lesson.start_time || "").slice(0, 10))}{lesson.trainer_name ? ` with ${lesson.trainer_name}` : ""}
      </li>)}</ul>
    </Card>}
    {view.note && <p className="text-[12px] text-equine-inkMuted">{view.note}</p>}
  </div>;
}

function Item({ item, reports, busy, change, reload, setNotice, requestConfig }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(item.text);
  const open = () => { setText(item.text); setEditing(true); };
  const save = async () => { if (await change(item, { text: text.trim() }, "Saved. The family sees the new wording.")) setEditing(false); };
  return <>
    {editing ? <div>
      <label className="text-[12px]">Item<textarea className={input} rows={2} maxLength={TEXT_LIMIT} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} /></label>
      <div className="flex gap-2 mt-2">
        <button type="button" className="btn-primary" disabled={busy || !text.trim()} onClick={save}>Save</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={() => setEditing(false)}>Cancel</button>
      </div>
    </div> : <>
      <p className="text-equine-ivory">{item.text}</p>
      <button type="button" className="underline text-[12.5px]" disabled={busy} onClick={open}>Edit</button>
    </>}
    {item.ai_drafted && <p className="text-[12px] text-equine-inkMuted" data-testid={`practice-ai-${item.id}`}>
      Drafted with AI and confirmed.{item.ai_sources?.length ? ` From: ${item.ai_sources.map((source) => source.label).join("; ")}` : ""}
    </p>}
    {item.earlier_versions?.length > 0 && <details className="text-[12px] mt-1">
      <summary>Earlier wording</summary>
      <ul className="list-disc pl-5">{item.earlier_versions.map((old) => <li key={old.text_version}>{old.text}</li>)}</ul>
    </details>}
    {reports.length > 0 && <ul className="mt-2">{reports.map((report) => <Report key={report.id} report={report} reload={reload} setNotice={setNotice} requestConfig={requestConfig} />)}</ul>}
  </>;
}

function Report({ report, reload, setNotice, requestConfig }) {
  const [replying, setReplying] = useState(false);
  const [text, setText] = useState("");
  const [shared, setShared] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const ids = useRequestIds();
  const answered = report.response;
  const open = () => { setText(answered?.text || ""); setShared(false); setMessage(""); setReplying(true); };
  const send = async () => {
    setBusy(true);
    setMessage("");
    try {
      const body = { text: text.trim(), shared, ...(answered ? { replaces_responded_at: answered.responded_at } : {}) };
      await api.put(`/practice-reports/${encodeURIComponent(report.id)}/response`, { request_id: ids.idFor([report.id, body]), ...body }, requestConfig);
      ids.reset();
      setReplying(false);
      setNotice(shared ? "Reply saved. The family can see it." : "Reply saved. The family can't see it.");
      await reload();
    } catch (err) {
      if (err?.response?.data?.detail?.code === "response_changed") { setReplying(false); setNotice(errorText(err, "This report changed.")); await reload(); return; }
      setMessage(errorText(err, "This reply could not be saved."));
    } finally {
      setBusy(false);
    }
  };
  return <li className="mt-2 border-l-2 border-equine-graphite/60 pl-3 text-[13px]" data-testid={`practice-report-${report.id}`}>
    <p>Practised {dayLabel(report.practiced_on)}{report.note ? `: ${report.note}` : ""}</p>
    <p className="text-[12px] text-equine-inkMuted">{report.label}</p>
    {report.item_changed_since && <p className="text-[12px] text-equine-inkMuted">The item has changed since this report.</p>}
    {answered && <p className="mt-1">Your reply: {answered.text} <span className="text-[12px] text-equine-inkMuted">({answered.shared ? "the family can see this" : "the family can't see this"})</span></p>}
    {replying ? <div className="mt-2">
      <label className="text-[12px]">Reply<textarea className={input} rows={2} maxLength={TEXT_LIMIT} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} /></label>
      <label className="text-[12.5px] inline-flex items-center gap-2 mt-2">
        <input type="checkbox" checked={shared} disabled={busy} onChange={(e) => setShared(e.target.checked)} /> Share this reply with the family
      </label>
      {message && <p role="alert" className="mt-1">{message}</p>}
      <div className="flex gap-2 mt-2">
        <button type="button" className="btn-primary" disabled={busy || !text.trim()} onClick={send}>{busy ? "Saving…" : "Save reply"}</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={() => setReplying(false)}>Cancel</button>
      </div>
    </div> : <button type="button" className="underline text-[12.5px]" onClick={open}>{answered ? "Replace reply" : "Reply"}</button>}
  </li>;
}

function AddItem({ riderId, onSaved, requestConfig }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const ids = useRequestIds();
  const save = async () => {
    setBusy(true);
    setMessage("");
    try {
      const value = text.trim();
      await api.post(`/riders/${encodeURIComponent(riderId)}/practice-items`, { request_id: ids.idFor([riderId, value]), text: value }, requestConfig);
      ids.reset();
      setText("");
      setMessage("Added. The family can see it.");
      await onSaved();
    } catch (err) { setMessage(errorText(err, "This item could not be added.")); }
    finally { setBusy(false); }
  };
  return <Card>
    <h2 className="font-display text-2xl text-equine-ivory">Add an item</h2>
    <label className="text-[12px] block mt-2">Item<textarea className={input} rows={2} maxLength={TEXT_LIMIT} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} /></label>
    <button type="button" className="btn-primary mt-3" disabled={busy || !text.trim()} onClick={save}>Add to the list</button>
    {message && <p role="status" className="mt-2 text-[13px]">{message}</p>}
  </Card>;
}
