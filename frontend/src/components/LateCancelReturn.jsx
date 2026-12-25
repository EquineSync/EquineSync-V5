import React, { useId, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { newRequestId, refusalText } from "../lib/recordWrites";

// FF-14-R002, EX5 and AQ2: a family's late cancel used an allowance unit, and the trainer may give it back
// (POST /lessons/{id}/allowance-return). An answer that is lost is asked again with the same request id and note, so
// the server answers it as the first and the unit is never returned twice. 408 and 429 say nothing about the write.
// A refusal of that second ask doesn't prove the first did nothing (the trainer's access may have changed since), so
// it never says the unit wasn't returned: the lesson is read again, and it shows what the server holds.
// FF-14-R007-b: with no unit, the late cancel used a package credit, and the credit prop gives that back with the same
// action. Its answer is confirmed by the lesson's package state, never by a unit's.
const UNSURE = [408, 429];
const UNCONFIRMED = "We couldn’t confirm this return. Check again. It won’t be returned twice.";
const UNKNOWN = "We couldn’t confirm whether this was returned. Check the lesson before you try again.";

export default function LateCancelReturn({ lesson, use, credit = false, scope, refresh }) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [sent, setSent] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const opener = useRef(null);
  const noteId = useId();
  const who = lesson.rider_name || "the rider";
  const units = credit ? "" : `${use.unit_quarters / 4} ${use.unit_quarters === 4 ? "unit" : "units"}`;
  const what = credit ? "Credit" : "Unit";

  const send = async () => {
    if (busy) return;
    const retry = Boolean(sent);
    const body = sent || { request_id: newRequestId(), reason: note.trim() || null };
    const current = scope.capture();
    setBusy(true); setError(""); setSent(body);
    try {
      const { data } = await api.post(`/lessons/${encodeURIComponent(lesson.id)}/allowance-return`, body, scope.requestConfig);
      if (!current()) return;
      if ((credit ? data?.package_allocation_state : data?.allowance_state) !== "returned") throw new Error("The return was not confirmed");
      setSent(null); setNote(""); setOpen(false);
      toast.success(`${what} returned`);
      await refresh();
    } catch (err) {
      if (!current()) return;
      const status = err?.response?.status;
      if (status >= 400 && status < 500 && !UNSURE.includes(status)) {
        setSent(null);
        setError(retry ? UNKNOWN : refusalText(err, `The ${what.toLowerCase()} wasn’t returned.`));
        refresh();
      } else {
        setError(UNCONFIRMED);
      }
    } finally {
      if (current()) setBusy(false);
    }
  };
  const close = () => { setOpen(false); setNote(""); setError(""); opener.current?.focus(); };

  return <div className="basis-full space-y-2" data-testid={`lesson-${credit ? "credit" : "allowance"}-return-${lesson.id}`}>
    <button ref={opener} type="button" className="btn-secondary text-sm !py-2 !px-3" aria-expanded={open}
      aria-label={`Return ${what} for ${who}`} onClick={() => setOpen(true)}>Return {what}</button>
    {open && <div className="border border-equine-hairline rounded-xl p-3 space-y-2 max-w-lg">
      {credit
        ? <p className="text-sm">This late cancel used one of {who}’s package credits. Returning it gives it back to that
          package. If the package’s credits have already expired, it follows the package’s expiry terms instead. It can’t
          be undone here.</p>
        : <p className="text-sm">This late cancel used {units} of {who}’s allowance. Returning it puts it back in the
          allowance period the lesson was in. It can’t be undone here.</p>}
      <label htmlFor={noteId} className="block text-sm">Reason (optional)</label>
      <textarea id={noteId} rows={2} maxLength={500} value={note} disabled={busy || Boolean(sent)}
        onChange={(e) => setNote(e.target.value)}
        className="w-full bg-equine-soft border border-equine-field rounded-lg px-3 py-2 text-sm" />
      {error && <p role="alert" className="text-sm">{error}</p>}
      <div className="flex gap-2">
        <button type="button" className="btn-primary text-sm !py-2 !px-3" disabled={busy} onClick={send}>
          {sent ? "Check Again" : `Return ${what}`}</button>
        {!sent && <button type="button" className="btn-secondary text-sm !py-2 !px-3" disabled={busy} onClick={close}>Close</button>}
      </div>
    </div>}
  </div>;
}
