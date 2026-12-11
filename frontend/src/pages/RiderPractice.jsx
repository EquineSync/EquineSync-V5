import React, { useCallback, useEffect, useRef, useState } from "react";
import { PrivatePracticeFile } from "../components/PrivatePracticeFile";
import { PracticeReportItemNote } from "../components/PracticeReportItemNote";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { Card, PageHeader } from "../components/Primitives";
import { barnTime, LESSON_TIME } from "../lib/barnTime";
import { dayLabel, errorText, useRequestIds } from "../lib/riderAssessments";

// FF-16-R002/R006: barn management and a rider's trainer keep the rider's practice list here: add, edit, reorder and
// archive items, and reply to what the family reports. The server decides who may keep which rider's list. A reply
// goes to the family only when the person ticks the box, each time.
const TEXT_LIMIT = 1000;
const input = "block mt-1 w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory text-[13px] min-h-[40px]";
const CHANGED = new Set(["item_changed", "response_changed", "no_change"]);
const UNCONFIRMED = "We couldn't confirm this was saved. Check the list before saving again.";
const lostAnswer = (err) => !err?.response || err.response.status >= 500;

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

  // Answers are read the same way everywhere: a refusal that means the screen is out of date reads the list again and
  // says so, and a lost answer reads it too, because the save may have landed. Its request id is kept for a resend.
  const save = async (send, done) => {
    if (busy) return false;
    setBusy(true);
    setNotice("");
    try {
      await send();
      ids.reset();
      if (done) setNotice(done);
      await reload();
      return true;
    } catch (err) {
      const lost = lostAnswer(err);
      if (!lost) ids.reset();
      setNotice(lost ? UNCONFIRMED : errorText(err, "This change could not be saved."));
      if (lost || CHANGED.has(err?.response?.data?.detail?.code)) await reload();
      return false;
    } finally {
      setBusy(false);
    }
  };
  const change = (item, patch, done) => {
    const body = { version: item.version, ...patch };
    return save(() => api.patch(`/practice-items/${encodeURIComponent(item.id)}`, { request_id: ids.idFor([item.id, body]), ...body }, requestConfig), done);
  };
  const move = (from, to) => {
    const next = active.map((item) => item.id);
    next.splice(to, 0, next.splice(from, 1)[0]);
    return save(() => api.put(`/riders/${encodeURIComponent(riderId)}/practice-order`, { item_ids: next }, requestConfig));
  };

  return <div className="space-y-5">
    <AddItem riderId={riderId} onSaved={reload} requestConfig={requestConfig} />
    <Card>
      <h2 className="font-display text-2xl text-equine-ivory">On the list</h2>
      {notice && <p role="status" className="mt-2 text-[13px]">{notice}</p>}
      {active.length === 0 && <p className="mt-2 text-[13px]">No practice items are on the list.</p>}
      {/* One flat list for both groups: an item archived or restored by someone else keeps an open edit or reply. */}
      <ul className="mt-2 space-y-4">{[
        ...active.map((item, i) => <li key={item.id} className="border border-equine-graphite/60 rounded-xl p-3" data-testid={`practice-item-${item.id}`}>
          <Item media={view.private_media_enabled} item={item} reports={reportsFor(item)} busy={busy} change={change} reload={reload} setNotice={setNotice} requestConfig={requestConfig}>
            <div className="flex flex-wrap gap-2 mt-2">
              <button type="button" className="btn-secondary" disabled={busy || i === 0} onClick={() => move(i, i - 1)}>Move up</button>
              <button type="button" className="btn-secondary" disabled={busy || i === active.length - 1} onClick={() => move(i, i + 1)}>Move down</button>
              <button type="button" className="btn-secondary" disabled={busy} onClick={() => change(item, { status: "archived" }, "Archived. The family's list no longer shows this item.")}>Archive</button>
            </div>
          </Item>
        </li>),
        ...(archived.length > 0 ? [<li key="archived-heading">
          <h2 className="font-display text-2xl text-equine-ivory">Archived</h2>
          <p className="mt-1 text-[12px] text-equine-inkMuted">The family's list doesn't show these items. Their earlier reports still show the words they were made against.</p>
        </li>] : []),
        ...archived.map((item) => <li key={item.id} className="border border-equine-graphite/60 rounded-xl p-3" data-testid={`practice-item-${item.id}`}>
          <Item media={view.private_media_enabled} item={item} reports={reportsFor(item)} busy={busy} change={change} reload={reload} setNotice={setNotice} requestConfig={requestConfig}>
            <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => change(item, { status: "active" }, "Back on the list.")}>Restore</button>
          </Item>
        </li>),
      ]}</ul>
    </Card>
    {(view.observed_lessons || []).length > 0 && <Card>
      <h2 className="font-display text-2xl text-equine-ivory">Lessons recorded as completed</h2>
      <ul className="mt-2 text-[13px] list-disc pl-5">{view.observed_lessons.map((lesson) => <li key={lesson.id}>
        {barnTime(lesson.start_time, view.barn_timezone, LESSON_TIME, "Not recorded")}{lesson.trainer_name ? ` with ${lesson.trainer_name}` : ""}
      </li>)}</ul>
    </Card>}
    {view.note && <p className="text-[12px] text-equine-inkMuted">{view.note}</p>}
  </div>;
}

// Its actions (children) wait while an edit or a reply is open, so nothing moves the item out from under the words.
function Item({ media, item, reports, busy, change, reload, setNotice, requestConfig, children }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(item.text);
  const [read, setRead] = useState(item.version); // the version this edit started from, whatever has loaded since
  const [replies, setReplies] = useState(0);
  // Its own save, landed behind a lost answer, isn't someone else's change: saving again replays it and closes the edit.
  const moved = editing && item.version !== read && item.text !== text.trim();
  const open = () => { setText(item.text); setRead(item.version); setEditing(true); };
  // The reports listed under this item were made against the words it had then, and keep them.
  const kept = reports.length > 0 ? " Their earlier reports keep the words they were made against." : "";
  const done = item.status === "active" ? `Saved. The family sees the new wording.${kept}` : "Saved. This item is archived, so the family's list doesn't show it.";
  const save = async () => { if (await change(item, { text: text.trim(), version: read }, done)) setEditing(false); };
  return <>
    {editing ? <div>
      <label className="text-[12px]">Item<textarea className={input} rows={2} maxLength={TEXT_LIMIT} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} /></label>
      {moved && <div className="text-[13px] mt-2" data-testid={`practice-moved-${item.id}`}>
        <p>Someone changed this item. It now reads: {item.text}</p>
        <button type="button" className="btn-secondary mt-1" disabled={busy} onClick={() => setRead(item.version)}>I've read it, keep my edit</button>
      </div>}
      <div className="flex gap-2 mt-2">
        <button type="button" className="btn-primary" disabled={busy || moved || !text.trim()} onClick={save}>Save</button>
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
    {reports.length > 0 && <ul className="mt-2">{reports.map((report) => <Report media={media} key={report.id} report={report} reload={reload} setNotice={setNotice} requestConfig={requestConfig}
      onForm={(opened) => setReplies((now) => now + (opened ? 1 : -1))} />)}</ul>}
    {!editing && replies === 0 && children}
  </>;
}

function Report({ media, report, reload, setNotice, requestConfig, onForm }) {
  const [replying, setReplying] = useState(false);
  const [text, setText] = useState("");
  const [shared, setShared] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [read, setRead] = useState(null); // the reply this one replaces, as it stood when the form opened
  const ids = useRequestIds();
  const answered = report.response;
  const moved = replying && (answered?.responded_at || null) !== read;
  const form = useRef({ opened: false, onForm });
  form.current.onForm = onForm;
  useEffect(() => () => { if (form.current.opened) form.current.onForm(false); }, []); // a report that leaves with its form open
  const toggle = (opened) => { form.current.opened = opened; setReplying(opened); onForm(opened); };
  const open = () => { setText(answered?.text || ""); setShared(false); setMessage(""); setRead(answered?.responded_at || null); toggle(true); };
  const send = async () => {
    setBusy(true);
    setMessage("");
    try {
      const body = { text: text.trim(), shared, ...(read ? { replaces_responded_at: read } : {}) };
      await api.put(`/practice-reports/${encodeURIComponent(report.id)}/response`, { request_id: ids.idFor([report.id, body]), ...body }, requestConfig);
      ids.reset();
      toggle(false);
      setNotice(shared ? "Reply saved. The family can see it." : "Reply saved. The family can't see it.");
      await reload();
    } catch (err) {
      const lost = lostAnswer(err);
      if (!lost) ids.reset();
      setMessage(lost ? UNCONFIRMED : errorText(err, "This reply could not be saved."));
      if (lost || err?.response?.data?.detail?.code === "response_changed") await reload(); // the words stay in the box
    } finally {
      setBusy(false);
    }
  };
  return <li className="mt-2 border-l-2 border-equine-graphite/60 pl-3 text-[13px]" data-testid={`practice-report-${report.id}`}>
    <p>Practised {dayLabel(report.practiced_on)}{report.note ? `: ${report.note}` : ""}</p>
    <p className="text-[12px] text-equine-inkMuted">{report.label}</p>
    <PracticeReportItemNote report={report} />
    {media && <PrivatePracticeFile reportId={report.id} />}
    {answered && <p className="mt-1">Reply: {answered.text} <span className="text-[12px] text-equine-inkMuted">({answered.shared ? "the family can see this" : "the family can't see this"})</span></p>}
    {replying ? <div className="mt-2">
      <label className="text-[12px]">Reply<textarea className={input} rows={2} maxLength={TEXT_LIMIT} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} /></label>
      <label className="text-[12.5px] inline-flex items-center gap-2 mt-2">
        <input type="checkbox" checked={shared} disabled={busy} onChange={(e) => setShared(e.target.checked)} /> Share this reply with the family
      </label>
      {message && <p role="alert" className="mt-1">{message}</p>}
      {moved && <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => setRead(answered?.responded_at || null)}>I've read the reply above, replace it</button>}
      <div className="flex gap-2 mt-2">
        <button type="button" className="btn-primary" disabled={busy || moved || !text.trim()} onClick={send}>{busy ? "Saving…" : "Save reply"}</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={() => toggle(false)}>Cancel</button>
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
    } catch (err) {
      const lost = lostAnswer(err);
      if (!lost) ids.reset();
      setMessage(lost ? UNCONFIRMED : errorText(err, "This item could not be added."));
      if (lost) await onSaved();
    } finally { setBusy(false); }
  };
  return <Card>
    <h2 className="font-display text-2xl text-equine-ivory">Add an item</h2>
    <label className="text-[12px] block mt-2">Item<textarea className={input} rows={2} maxLength={TEXT_LIMIT} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} /></label>
    <button type="button" className="btn-primary mt-3" disabled={busy || !text.trim()} onClick={save}>Add to the list</button>
    {message && <p role="status" className="mt-2 text-[13px]">{message}</p>}
  </Card>;
}
