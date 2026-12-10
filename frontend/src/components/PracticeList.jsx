import React, { useEffect, useRef, useState } from "react";
import { PracticeFileChoice, PrivatePracticeFile, uploadPracticeFile } from "./PrivatePracticeFile";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { barnTime, LESSON_TIME } from "../lib/barnTime";

// FF-16-R002/R005/R006: a rider's practice list on My Lessons, for the rider and for a guardian. Shown only where the
// server says practice is on. The server decides who may read it: a minor's own login is refused, and their guardian
// keeps the list. Reports are the family's own account; lessons the trainer completed stay a separate list.
const NOTE_LIMIT = 1000;
const newId = () => `report-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
export const barnToday = (zone, now = new Date()) => {
  const format = (timeZone) => new Intl.DateTimeFormat("en-CA", { timeZone }).format(now);
  try { return format(zone || undefined); } catch { return format(undefined); } // a zone this browser doesn't know
};
const dayText = (day) => new Date(`${day}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};

function Report({ report, media }) {
  return <li className="mt-2 border-l-2 border-equine-hairline pl-3" data-testid={`practice-report-${report.id}`}>
    <p className="text-sm">Practised {dayText(report.practiced_on)}{report.note ? `: ${report.note}` : ""}</p>
    <p className="text-[12px] text-equine-inkMuted">{report.label}</p>
    {report.item_changed_since && <p className="text-[12px] text-equine-inkMuted">The item has changed since this report.</p>}
    {media && <PrivatePracticeFile reportId={report.id} family />}
    {report.response && <p className="text-sm mt-1">Trainer's reply: {report.response.text}</p>}
  </li>;
}

function ReportForm({ item, media, zone, requestConfig, attempts, saving, setSaving, onDone, onChanged, onRefused, onLost }) {
  const today = barnToday(zone);
  const [selection, setSelection] = useState(null);
  const [day, setDay] = useState(today);
  const [note, setNote] = useState("");
  const [message, setMessage] = useState("");

  const send = async (event) => {
    event.preventDefault();
    if (saving) return;
    if (selection && (!selection.accepted || selection.version !== item.version || selection.file.type !== "image/png" ||
        !selection.file.size || selection.file.size > 1048576)) {
      setMessage("Select a PNG up to 1 MiB and confirm who may review it.");
      return;
    }
    const text = note.trim();
    // Kept above the form. After a lost answer the same report goes again exactly as first sent, with its request id and
    // item version, even if the item has changed since: the server replays it, and only a refusal proves nothing was kept.
    const prior = attempts.current[item.id];
    const attempt = prior?.day === day && prior?.text === text && prior.selection === selection ? prior : {
      id: newId(), day, text, version: item.text_version, selection, expiresAt: new Date(Date.now() + 7 * 86400000).toISOString(),
    };
    attempts.current[item.id] = attempt;
    setSaving(true);
    setMessage("");
    try {
      if (selection && !attempt.evidence) {
        attempt.evidence = await uploadPracticeFile(item.id, selection, attempt, requestConfig);
      }
      const evidence = attempt.evidence;
      await api.post(`/practice-items/${encodeURIComponent(item.id)}/reports`,
        { request_id: attempt.id, item_version: attempt.version, practiced_on: day, note: text || null, ...(evidence && { evidence }) }, requestConfig);
      delete attempts.current[item.id]; // saved: the next report is a new one, even with the same words
      onDone();
    } catch (error) {
      const code = error?.response?.data?.detail?.code;
      const status = error?.response?.status;
      const lost = !error?.response || status >= 500;
      if (!lost) delete attempts.current[item.id];
      if (selection && status === 404) {
        setMessage("Private review is unavailable. Check the file, reviewer and current practice item. "
          + "To withdraw a photo consent that is still outstanding, reopen My lessons or Settings → Your data.");
        onLost();
        return;
      }
      if (code === "item_changed" || code === "item_archived") { onChanged(refusal(error, "This item changed. Check it and report again.")); return; }
      if ([401, 403, 404].includes(status)) { onRefused(status, refusal(error, "This report could not be saved.")); return; }
      if (lost) { setMessage("We couldn't confirm this was saved. Check the list before saving again."); onLost(); return; }
      setMessage(refusal(error, "This report could not be saved."));
    } finally {
      setSaving(false);
    }
  };

  return <form className="mt-2 space-y-2" onSubmit={send} data-testid={`practice-form-${item.id}`}>
    <label className="block text-sm">Date practised
      <input type="date" className="input-field mt-1" value={day} max={today} required disabled={saving} onChange={(e) => setDay(e.target.value)} />
    </label>
    <label className="block text-sm">Note (optional)
      <textarea className="input-field mt-1 w-full" rows={2} maxLength={NOTE_LIMIT} value={note} disabled={saving} onChange={(e) => setNote(e.target.value)} />
    </label>
    {media && <PracticeFileChoice item={item} requestConfig={requestConfig} disabled={saving} selection={selection} onChange={setSelection} />}
    {message && <p role="alert" className="text-sm">{message}</p>}
    <button type="submit" className="btn-secondary" disabled={saving || !day}>{saving ? "Saving…" : "Save report"}</button>
  </form>;
}

export default function PracticeList({ riderId, zone }) {
  const [view, setView] = useState(null);
  const [logging, setLogging] = useState(null);
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false); // the list holds still until a save answers, so its answer always lands
  const epoch = useRef(0);
  const opened = useRef(false);
  const attempts = useRef({});
  const { capture, requestConfig, locked, lock } = useOperationalContext(() => { epoch.current += 1; attempts.current = {}; opened.current = false; setView(null); setLogging(null); });
  useEffect(() => {
    epoch.current += 1; opened.current = false; attempts.current = {}; setView(null); setLogging(null); setMessage("");
    return () => { epoch.current += 1; opened.current = false; };
  }, [riderId]);

  const read = async () => {
    if (locked) return;
    const generation = ++epoch.current;
    const context = capture();
    const stillOurs = () => context() && epoch.current === generation;
    opened.current = true;
    setView((now) => (now?.result ? now : { loading: true }));
    try {
      const { data } = await api.get(`/my-practice/${encodeURIComponent(riderId)}`, requestConfig);
      if (!stillOurs()) return;
      if (data?.rider_id !== riderId || !Array.isArray(data?.items) || !Array.isArray(data?.self_reports) || !Array.isArray(data?.observed_lessons)) throw new Error("Unavailable");
      setView({ result: data });
    } catch (error) {
      if (!stillOurs()) return;
      const status = error?.response?.status;
      if (status === 401 || status === 404) { lock(); return; }
      // A minor's own login: the server says who keeps the list, and nothing already shown stays.
      if (status === 403) { setLogging(null); setMessage(""); setView({ error: refusal(error, "This practice list is not available to you.") }); return; }
      const failed = "The practice list could not be loaded. You can try again.";
      setView((now) => (now?.result ? { ...now, error: failed } : { error: failed }));
    }
  };
  const close = () => { epoch.current += 1; opened.current = false; setView(null); setLogging(null); setMessage(""); };
  const again = () => { if (opened.current) read(); }; // an answer that lands after Close doesn't reopen the list

  if (locked) return <p role="status" className="mt-5">The practice list is unavailable. Reopen your lesson workspace to check your current access.</p>;
  const result = view?.result;
  const current = new Set((result?.items || []).map((item) => item.id));
  const earlier = (result?.self_reports || []).filter((report) => !current.has(report.item_id));
  return <section aria-label="Practice list" className="mt-6" data-testid={`practice-list-${riderId}`}>
    <h3 className="font-semibold mb-3">Practice list</h3>
    <div className="flex gap-3">
      <button type="button" className="btn-secondary" disabled={view?.loading || saving} onClick={read}>{view ? "Refresh practice list" : "Open practice list"}</button>
      {view && <button type="button" className="underline" disabled={saving} onClick={close}>Close practice list</button>}
    </div>
    {view?.loading && <p role="status">Reading the practice list…</p>}
    {view?.error && <p role="alert" className="mt-2">{view.error}</p>}
    {message && <p role="status" className="mt-2">{message}</p>}
    {result && <div className="mt-3">
      {result.items.length === 0 ? <p>No practice items are on the list right now.</p> : <ul className="space-y-3">
        {result.items.map((item) => <li key={item.id} className="border border-equine-hairline rounded-xl p-4" data-testid={`practice-item-${item.id}`}>
          <p className="font-medium">{item.text}</p>
          {item.ai_note && <p className="text-[12px] text-equine-inkMuted" data-testid={`practice-ai-note-${item.id}`}>{item.ai_note}</p>}
          <button type="button" className="underline text-sm mt-1" aria-expanded={logging === item.id} disabled={saving}
            onClick={() => { setLogging((now) => (now === item.id ? null : item.id)); setMessage(""); }}>
            {logging === item.id ? "Cancel" : "Log practice"}
          </button>
          {logging === item.id && <ReportForm media={result.private_media_enabled} item={item} zone={zone} requestConfig={requestConfig} attempts={attempts} saving={saving} setSaving={setSaving}
            onDone={() => { setLogging(null); setMessage("Practice logged."); again(); }}
            onChanged={(text) => { setMessage(text); again(); }} onLost={again}
            onRefused={(status, text) => { if (status !== 403) { lock(); return; } setMessage(text); again(); }} />}
          <ul>{result.self_reports.filter((report) => report.item_id === item.id).map((report) => <Report key={report.id} report={report} media={result.private_media_enabled} />)}</ul>
        </li>)}
      </ul>}
      {earlier.length > 0 && <>
        <h4 className="font-semibold mt-4">Reports on items no longer on the list</h4>
        <ul>{earlier.map((report) => <Report key={report.id} report={report} media={result.private_media_enabled} />)}</ul>
      </>}
      {result.observed_lessons.length > 0 && <>
        <h4 className="font-semibold mt-4">Lessons the trainer recorded as completed</h4>
        <ul className="list-disc pl-5">{result.observed_lessons.map((lesson) => <li key={lesson.id}>
          {barnTime(lesson.start_time, zone, LESSON_TIME, "Not recorded")}{lesson.trainer_name ? ` with ${lesson.trainer_name}` : ""}
        </li>)}</ul>
      </>}
      {result.note && <p className="text-sm text-equine-inkMuted mt-3">{result.note}</p>}
    </div>}
  </section>;
}
