import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import CitedSummary from "./CitedSummary";

// FF-16-R003 (AI_FEATURES=assistant_practice_checklist, founder C88): draft practice items for one lesson's rider.
// The trainer picks what is sent, then edits and confirms each item; only a confirmed item reaches the rider, with
// a small note the server adds. Shown only where the server offers it (Lessons.jsx asks once per page).
const KIND = "practice-checklist";
const TEXT_LIMIT = 1000;
const newId = () => `practice-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
// The server read the draft and refused before saving, whatever the status: nothing was added.
const DRAFT_UNREADABLE = new Set(["summary_unavailable", "ai_original_source_unavailable"]);
const refusalText = (err) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || "This item could not be saved. Try again.";
};

function Review({ draft, onDone, onDiscard }) {
  // One request id per row, so a retry after a lost answer can't add the item twice, even if its text was edited since.
  const [rows, setRows] = useState(draft.points.map((p, point) => ({ requestId: newId(), point, text: p.text, keep: true, from: p.sources.map((s) => s.label).join("; ") })));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const counts = useRef({ added: 0, unedited: 0 });
  const chosen = rows.filter((row) => row.keep && row.text.trim());

  const change = (index, patch) => setRows((now) => now.map((row, i) => (i === index ? { ...row, ...patch } : row)));

  const confirm = async () => {
    if (busy || !chosen.length) return;
    setBusy(true);
    setMessage("");
    const left = [...rows];
    try {
      for (const row of chosen) {
        try {
          await api.post(`/riders/${encodeURIComponent(draft.riderId)}/practice-items`,
            { request_id: row.requestId, text: row.text.trim(), ai_draft: { job_id: draft.jobId, point: row.point } });
        } catch (err) {
          // Added before an answer was lost, and edited since: the first text stands.
          if (err?.response?.data?.detail?.code !== "request_id_reused") throw err;
          counts.current.unedited += 1;
        }
        counts.current.added += 1;
        left.splice(left.indexOf(row), 1);
      }
      onDone(counts.current);
    } catch (err) {
      setRows(left);
      const { added, unedited } = counts.current;
      const lost = (!err?.response || err.response.status >= 500) && !DRAFT_UNREADABLE.has(err?.response?.data?.detail?.code);
      setMessage(`${added ? `${added} added. ` : ""}${unedited ? `${unedited} had already been added, so the later edit was not saved. ` : ""}${lost ? "An item may have been added. Confirm again to check; it won't be added twice." : refusalText(err)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-2 space-y-2" data-testid="practice-draft-review">
      <div className="text-[12.5px] text-equine-inkMuted">
        Edit each item. Only what you confirm reaches the rider, with a small note: drafted with AI, confirmed by your trainer.
      </div>
      {rows.map((row, i) => (
        <div key={i} className="rounded-lg border border-equine-hairline px-3 py-2">
          <label className="flex items-center gap-2 text-[12.5px] text-equine-ink">
            <input type="checkbox" checked={row.keep} disabled={busy} onChange={(e) => change(i, { keep: e.target.checked })}
              data-testid={`practice-draft-keep-${i}`} />
            Include this item
          </label>
          <textarea className="input-field mt-1 w-full text-[13px]" rows={2} maxLength={TEXT_LIMIT} value={row.text} disabled={busy}
            aria-label={`Item ${i + 1}`} onChange={(e) => change(i, { text: e.target.value })} data-testid={`practice-draft-text-${i}`} />
          <div className="text-[12px] text-equine-inkMuted">From: {row.from}</div>
        </div>
      ))}
      {message && <div className="text-[12.5px] text-equine-clay" role="status">{message}</div>}
      <div className="flex gap-2 flex-wrap">
        <button type="button" className="btn-primary text-[12px] !py-2 !px-3" disabled={busy || !chosen.length} onClick={confirm}
          data-testid="practice-draft-confirm">
          {busy ? "Adding..." : `Confirm and add ${chosen.length} item${chosen.length === 1 ? "" : "s"}`}
        </button>
        <button type="button" className="btn-secondary text-[12px] !py-2 !px-3" disabled={busy} onClick={onDiscard}
          data-testid="practice-draft-discard">Discard</button>
      </div>
    </div>
  );
}

function Draft({ lessonId, riderId }) {
  const [choices, setChoices] = useState(null);
  const [picked, setPicked] = useState([]);
  const [draft, setDraft] = useState(null);
  const [message, setMessage] = useState("");

  useEffect(() => {
    let live = true;
    api.get(`/ai/summaries/${KIND}/context`, { params: { subject: lessonId } })
      .then(({ data }) => { if (live) setChoices(data.choices || []); })
      .catch((err) => { if (live) setMessage(refusalText(err)); });
    return () => { live = false; };
  }, [lessonId]);

  const toggle = (id) => setPicked((now) => (now.includes(id) ? now.filter((key) => key !== id) : [...now, id]));
  const use = (_text, data) => {
    setMessage("");
    setDraft({ points: data.summary.points, jobId: data.job.id, riderId });
  };

  if (!choices) return message ? <div className="text-[12.5px] text-equine-inkMuted mt-2" role="status">{message}</div> : null;
  if (draft) {
    return (
      <Review draft={draft} onDiscard={() => setDraft(null)}
        onDone={({ added, unedited }) => {
          setDraft(null);
          setMessage(`${added} item${added === 1 ? "" : "s"} added to the rider's practice list.${unedited ? ` ${unedited} had already been added, so the later edit was not saved.` : ""}`);
        }} />
    );
  }
  return (
    <div className="mt-2 space-y-2">
      {message && <div className="text-[12.5px] text-equine-ink" role="status" data-testid="practice-draft-saved">{message}</div>}
      <fieldset data-testid="practice-draft-choices">
        <legend className="text-[12.5px] text-equine-inkMuted">
          {choices.length ? "The lesson's details are always used. Pick anything else to use:" : "Only the lesson's details will be used."}
        </legend>
        {choices.map((choice) => (
          <label key={choice.id} className="flex items-center gap-2 text-[13px] text-equine-ink">
            <input type="checkbox" checked={picked.includes(choice.id)} onChange={() => toggle(choice.id)} data-testid={`practice-draft-pick-${choice.id}`} />
            {choice.label}
          </label>
        ))}
      </fieldset>
      <CitedSummary key={picked.join("|")} kind={KIND} subject={lessonId} selected={picked} prepareLabel="Draft items"
        useLabel="Edit and confirm" onUse={use} describe={() => "Only what you pick is sent. Nothing is saved or sent to the rider yet."} />
    </div>
  );
}

export default function PracticeChecklistDraft({ lessonId, riderId }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="basis-full" data-testid={`practice-draft-${lessonId}`}>
      <button type="button" className="text-[12px] text-equine-lilac underline underline-offset-2" onClick={() => setOpen((now) => !now)}
        aria-expanded={open} data-testid={`practice-draft-toggle-${lessonId}`}>
        {open ? "Hide AI practice checklist" : "AI practice checklist (optional)"}
      </button>
      {open && <Draft lessonId={lessonId} riderId={riderId} />}
    </div>
  );
}
