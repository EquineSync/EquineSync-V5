// FF-10-R007 slice 2 (CARE_REHAB_LIMITS_ENABLED): rehab sessions recorded over their limits, for barn management or a
// trainer to review. Shown nowhere when the lane is off (404) or the reader may not review (403), and never for a
// horse whose owner removed the reader (the server leaves those out). ``onAvailable`` tells the parent whether the
// lane is on: a 403 still means it is (a delegated stall-rest manager who is not a lead), a 404 that it is off.
// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a 5xx says "could not be loaded" with Try again, never "nothing over
// limits"; a 403 or 404 still shows nothing; a failed refresh after resolving keeps the rows, with the time they are
// from; each read says when it was made, on the barn's clock (`timezone`). ``onAvailable`` means what it did.
import React, { useEffect, useMemo, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDateTime } from "../lib/api";
import { reasonText } from "../lib/rehabLimits";
import useWidgetRead, { isRecord, isText, isTextList, listWhere } from "../hooks/useWidgetRead";
import ReadProblem from "./ReadProblem";
import SignInAgain from "./SignInAgain";
import WidgetReadNote from "./WidgetReadNote";
import { Card } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13px]";
// Its rows, each a record with its own id, or a failed read (never a row the card cannot show).
const pick = listWhere((item) => isText(item.task_title) && isTextList(item.reasons) && isText(item.recorded_by_name)
  && isText(item.created_at) && (item.check == null || (isRecord(item.check)
    && (item.check.total_minutes == null || typeof item.check.total_minutes === "number"))));

export default function RehabReviewItems({ horseId = null, className = "", onAvailable, timezone }) {
  const [open, setOpen] = useState(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const config = useMemo(() => (horseId ? { params: { horse_id: horseId } } : undefined), [horseId]);
  const [read, load, drop, hear] = useWidgetRead("/care/rehab-flags", pick, config);
  // The lane is on when the server answered, or refused a reader who may not review (403); off on a 404 or any failed
  // read, a dropped connection or an answer this cannot read included, as before.
  useEffect(() => {
    if (!onAvailable || read.status === "loading") return;
    onAvailable(read.status === "answered" || read.code === 403);
  }, [read, onAvailable]);
  const items = read.rows || [];
  if (read.status === "loading" || read.status === "refused" || (read.status === "answered" && items.length === 0)) return null;

  const resolve = async (id) => {
    if (!note.trim()) return;
    setBusy(true);
    try {
      await api.post(`/care/rehab-flags/${id}/resolve`, { note: note.trim() });
      drop(id);   // resolved: gone at once, whatever the refresh then does
      toast.success("Review item resolved"); setOpen(null); setNote(""); load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      // FF-01-R006 (R006-1c), the lead (24 Nov 2026): the resolve's own answer feeds the read. A 401 is the sign-in
      // line at once; a 403 removes the rows and reads again; a 404 drops this row and reads again.
      const heard = hear(err, id);
      // A 401 the card shows as its sign-in line is never also toasted. Every other answer is toasted, and so is a
      // 401 the card did not take up (a resolve made on the last horse), which no sign-in line says.
      if (!(heard && err?.response?.status === 401)) toast.error(detail?.message || (typeof detail === "string" ? detail : "Could not resolve it"));
      // An answer the read did not take up reads again, as before.
      if (!heard) load();
    } finally { setBusy(false); }
  };

  return (
    <Card hover={false} className={className} data-testid="rehab-review-items">
      <div className="label-eyebrow mb-1 flex items-center gap-2"><AlertTriangle className="w-3.5 h-3.5 text-equine-amber" aria-hidden="true" /> Rehab sessions over their limits</div>
      <p className="text-[12px] text-equine-inkMuted mb-1">Each session was recorded as it was logged. Check what happened; resolving it does not change the horse's restrictions.</p>
      {read.status === "failed" && !read.rows && (
        <ReadProblem kind="failed" what="Rehab sessions over their limits" testid="rehab-review-items" onRetry={load} retrying={read.retrying} />
      )}
      {read.status === "signedOut" && <SignInAgain testid="rehab-review-items" />}
      {items.map((item) => (
        <div key={item.id} className="py-2 hairline" data-testid={`rehab-review-item-${item.id}`}>
          <div className="text-equine-ivory text-[13.5px]">{item.task_title || "Rehab session"}</div>
          <div className="text-[12px] text-equine-inkMuted">{(item.reasons || []).map(reasonText).join(" · ")}</div>
          <div className="text-[12px] text-equine-inkMuted">
            {item.check?.total_minutes != null ? `${item.check.total_minutes} min recorded · ` : ""}
            {item.recorded_by_name || "Staff"} · {fmtDateTime(item.created_at)}
          </div>
          {open === item.id ? (
            <div className="mt-2 space-y-2">
              <input autoFocus aria-label="What was done about it" value={note} onChange={(e) => setNote(e.target.value)} placeholder="What was done about it"
                data-testid={`rehab-review-note-${item.id}`} className={input} />
              <div className="flex gap-2">
                <button type="button" disabled={!note.trim() || busy} onClick={() => resolve(item.id)}
                  data-testid={`rehab-review-resolve-${item.id}`} className="btn-primary text-[12px] !py-2 !px-3 disabled:opacity-40">Resolve</button>
                <button type="button" onClick={() => { setOpen(null); setNote(""); }} className="btn-secondary text-[12px] !py-2 !px-3">Not now</button>
              </div>
            </div>
          ) : (
            <button type="button" onClick={() => { setOpen(item.id); setNote(""); }} data-testid={`rehab-review-open-${item.id}`}
              aria-label={`Review ${item.task_title || "rehab session"}`}
              className="btn-secondary text-[12px] !py-1.5 !px-3 mt-2">Review</button>
          )}
        </div>
      ))}
      <WidgetReadNote read={read} timezone={timezone} testid="rehab-review-items" onRetry={load} />
    </Card>
  );
}
