// Owner transparency T5 (founder Q4, 31 Oct 2026 18:21Z): barn management reviews the notes staff wrote before owners
// could read care notes. Release one, release all (confirmed here, the count checked again on the server), or move a
// task note to a staff note; a check's or an alert's note is released, never moved (its owner already reads it).
// Shown only where the server offers the list (403/404 hide it) and something is left to review.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { History } from "lucide-react";
import { api, fmtDate } from "../lib/api";
import useCareRead from "../hooks/useCareRead";
import { Card } from "./Primitives";

const KIND = { check: "Daily check", alert: "Alert", event: "Task" };
const newRequestId = () => `legacy-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const detail = (err) => {
  const d = err?.response?.data?.detail;
  return (typeof d === "string" ? d : d?.message) || "That did not go through. Refresh and try again.";
};

export default function LegacyNotesReview() {
  const [state, setState] = useState({ data: null, hidden: false, failed: false });
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [confirmAll, setConfirmAll] = useState(false);
  const [confirmMove, setConfirmMove] = useState(null);  // a move cannot be undone: it asks first
  const epoch = useRef(0);
  const read = useCareRead(() => { epoch.current += 1; setState({ data: null, hidden: true, failed: false }); });

  const load = useCallback(async () => {
    const attempt = ++epoch.current;
    try {
      const { data } = await read("/care/legacy-notes");
      if (attempt !== epoch.current) return;
      if (!Array.isArray(data?.items)) throw new Error("not a list");
      setState({ data, hidden: false, failed: false });
    } catch (err) {
      if (attempt !== epoch.current) return;
      const status = err?.response?.status;
      setState({ data: null, hidden: status === 403 || status === 404, failed: !(status === 403 || status === 404) });
    }
  }, [read]);
  useEffect(() => { load(); return () => { epoch.current += 1; }; }, [load]);

  const act = async (path, body, done) => {
    if (busy) return;
    setBusy(true); setMessage("");
    try {
      const { data } = await api.post(path, { request_id: newRequestId(), ...body });
      setMessage(done(data));
    } catch (err) {
      setMessage(detail(err));
    } finally {
      setBusy(false); setConfirmAll(false); setConfirmMove(null);
      await load();
    }
  };

  if (state.hidden || (!state.data && !state.failed)) return null;
  if (state.failed) return (
    <Card hover={false} className="mb-6" data-testid="legacy-notes-review">
      <p className="text-[13px]" role="status">Notes to review could not be loaded.</p>
      <button type="button" className="btn-secondary mt-2" onClick={load}>Try again</button>
    </Card>
  );
  const { items, total, truncated, releases_automatically_on: auto } = state.data;
  const stale = Array.isArray(state.data.stale_moves) ? state.data.stale_moves : [];
  if (!total && !stale.length && !message) return null;
  return (
    <Card hover={false} className="mb-6" data-testid="legacy-notes-review">
      <div className="label-eyebrow mb-1 flex items-center gap-2"><History className="w-3.5 h-3.5" /> Notes to review</div>
      <p className="text-[12.5px] text-equine-platinum/60 mb-3">
        These notes were written before owners could read care notes. Release each one to the horse's owner, or move a
        task's note to a staff note. {auto ? <>Anything left is released on {fmtDate(auto)}.</> : null}
      </p>
      {message && <p className="text-[13px] mb-2" role="status" data-testid="legacy-notes-message">{message}</p>}
      {stale.length > 0 && (
        <div className="mb-4 rounded border border-equine-clay/40 p-3" data-testid="legacy-notes-stale">
          <div className="text-[13px] text-equine-ivory mb-1">Moves that did not finish</div>
          <p className="text-[12px] text-equine-platinum/60 mb-2">
            These notes were being moved to a staff note when something stopped. The owner does not see them. Finish
            the move, or send the note back to the list to release or move it again.
          </p>
          <ul className="divide-y divide-equine-hairline">
            {stale.map((item) => (
              <li key={`${item.kind}:${item.id}`} className="py-2 space-y-1" data-testid={`legacy-stale-${item.id}`}>
                <div className="text-[13px]">
                  {KIND[item.kind] || "Record"} · {(item.horses || []).map((h) => h.name || "A horse").join(", ")}
                  {item.move_started?.at ? <span className="text-equine-platinum/55"> · move started {fmtDate(item.move_started.at)}{item.move_started.by ? ` by ${item.move_started.by}` : ""}</span> : null}
                </div>
                {Object.entries(item.texts || {}).map(([label, text]) => (
                  <p key={label} className="text-[13px] whitespace-pre-wrap"><span className="text-equine-platinum/55">{label}: </span>{text}</p>
                ))}
                <div className="flex gap-2">
                  <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3" disabled={busy}
                          data-testid={`legacy-stale-resume-${item.id}`}
                          onClick={() => act(`/care/legacy-notes/${item.kind}/${encodeURIComponent(item.id)}/resume-move`, {}, () => "The move is finished; the owner will not see it.")}>
                    Finish the move</button>
                  <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3" disabled={busy}
                          data-testid={`legacy-stale-back-${item.id}`}
                          onClick={() => act(`/care/legacy-notes/${item.kind}/${encodeURIComponent(item.id)}/release-claim`, {}, () => "Back on the list to review.")}>
                    Back to the list</button>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
      {total > 0 && (
        <div className="flex flex-wrap items-center gap-2 mb-3">
          {!confirmAll ? (
            <button type="button" className="btn-secondary" disabled={busy || truncated} onClick={() => setConfirmAll(true)}
                    data-testid="legacy-notes-release-all">Release all {total}</button>
          ) : (
            <>
              <span className="text-[13px]">Release all {total} notes to the owners?</span>
              <button type="button" className="btn-primary" disabled={busy} data-testid="legacy-notes-release-all-confirm"
                      onClick={() => act("/care/legacy-notes/release-all", { expected_count: total, ids: items.map((i) => i.id) },
                        (d) => `${d.released} released${d.changed_meanwhile ? `, ${d.changed_meanwhile} already reviewed by someone else` : ""}.`)}>
                Yes, release all {total}</button>
              <button type="button" className="btn-secondary" disabled={busy} onClick={() => setConfirmAll(false)}>Cancel</button>
            </>
          )}
          {truncated && <span className="text-[12px] text-equine-platinum/60">Showing the first {items.length} of {total}; release them one by one.</span>}
        </div>
      )}
      <ul className="divide-y divide-equine-hairline">
        {items.map((item) => (
          <li key={`${item.kind}:${item.id}`} className="py-2 space-y-1" data-testid={`legacy-note-${item.kind}-${item.id}`}>
            <div className="text-[13px] text-equine-ivory">
              {KIND[item.kind] || "Record"} · {(item.horses || []).map((h) => h.name || "A horse").join(", ")}
              {item.at ? <span className="text-equine-platinum/55"> · {fmtDate(item.at)}</span> : null}
            </div>
            {Object.entries(item.texts || {}).map(([label, text]) => (
              <p key={label} className="text-[13px] whitespace-pre-wrap"><span className="text-equine-platinum/55">{label}: </span>{text}</p>
            ))}
            <div className="flex gap-2">
              <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3" disabled={busy}
                      data-testid={`legacy-note-release-${item.id}`}
                      onClick={() => act(`/care/legacy-notes/${item.kind}/${encodeURIComponent(item.id)}/release`, {}, () => "Released to the owner.")}>
                Release</button>
              {item.movable && confirmMove !== item.id && (
                <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3" disabled={busy}
                        data-testid={`legacy-note-move-${item.id}`} onClick={() => setConfirmMove(item.id)}>
                  Move to a staff note</button>
              )}
              {item.movable && confirmMove === item.id && (
                <>
                  <span className="text-[12.5px] self-center">Keep it from the owner as a staff note? This cannot be undone.</span>
                  <button type="button" className="btn-primary text-[12px] !py-1.5 !px-3" disabled={busy}
                          data-testid={`legacy-note-move-confirm-${item.id}`}
                          onClick={() => act(`/care/legacy-notes/${item.kind}/${encodeURIComponent(item.id)}/move`, {}, () => "Moved to a staff note; the owner will not see it.")}>
                    Yes, move it</button>
                  <button type="button" className="btn-secondary text-[12px] !py-1.5 !px-3" disabled={busy} onClick={() => setConfirmMove(null)}>Cancel</button>
                </>
              )}
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}
