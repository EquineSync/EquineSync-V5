// #1597: on a horse owner's and a guardian's dashboard, the emergency veterinary care clauses their barn or trainer
// asks them to approve: once for themselves, and a guardian once for each child they answer for. Each opens with every word of that version; the box must be ticked before Approve. A version
// that changed since it was opened is read again. Renders nothing when switched off, when nothing is waiting, and
// while the read hasn't answered or failed: it is a request, and the barn or trainer sees who has approved.
// An answer that comes after its dialog was closed updates the list and says what happened in a toast (a success or a
// refusal), and leaves any dialog opened since as it is.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Card } from "./Primitives";
import { AlertDialog, AlertDialogContent, AlertDialogDescription, AlertDialogTitle } from "./ui/alert-dialog";
import {
  APPROVAL_UNCONFIRMED, approveClause, childName, clauseChanged, forChild, noAnswer, readToApprove, refusalOf, waitingKey,
} from "../lib/emergencyCareClause";

export const APPROVE_BOX = "I have read this clause and approve it.";
export const CLAUSE_CHANGED = "This clause has changed since you opened it. Please read it again.";

const whose = (v) => (v.party === "trainer" ? `${v.party_name || "Your trainer"} (trainer)` : v.party_name || "Your barn");
const forWhom = (v) => (forChild(v) ? ` for ${childName(v)}` : "");

export default function EmergencyCareClauseApprovals({ className = "max-w-6xl mx-auto mb-8" }) {
  const [waiting, setWaiting] = useState(null);
  const [open, setOpenState] = useState(null);
  const [ticked, setTicked] = useState(false);
  const [sending, setSending] = useState(null);       // the waitingKey of the approval on its way
  const [error, setError] = useState("");
  const shown = useRef(null);                         // the version whose dialog is open now, for answers that come late
  const setOpen = (v) => { shown.current = v; setOpenState(v); };

  const load = useCallback(() => readToApprove()
    .then((rows) => setWaiting(Array.isArray(rows) ? rows : null))
    .catch(() => setWaiting(null)), []);
  useEffect(() => { load(); }, [load]);

  const close = () => { setOpen(null); setTicked(false); setError(""); };
  const approve = async () => {
    const version = open;
    if (!version || !ticked || sending === waitingKey(version)) return;
    const stillOpen = () => shown.current === version;
    setSending(waitingKey(version)); setError("");
    try {
      const rows = await approveClause(version);
      setWaiting(Array.isArray(rows) ? rows : []);
      toast.success(`You approved ${whose(version)}'s emergency care clause${forWhom(version)}.`);
      if (stillOpen()) close();
    } catch (err) {
      // With its dialog closed since, the refusal is said in a toast, naming the clause and the child it was for.
      const refusal = clauseChanged(err) ? CLAUSE_CHANGED
        : noAnswer(err) ? APPROVAL_UNCONFIRMED : refusalOf(err, "Your approval was not recorded.");
      if (!stillOpen()) toast.error(`${whose(version)}'s emergency care clause${forWhom(version)}: ${refusal}`);
      if (clauseChanged(err)) {
        if (stillOpen()) { setError(CLAUSE_CHANGED); setTicked(false); }
        const rows = await readToApprove().catch(() => null);
        if (Array.isArray(rows)) {
          setWaiting(rows);
          if (stillOpen()) {
            setOpen(rows.find((v) => v.party === version.party && v.party_id === version.party_id
              && (v.for_user_id ?? null) === (version.for_user_id ?? null)) || null);
          }
        }
      } else if (stillOpen()) {
        setError(refusal);
      }
    } finally {
      setSending((key) => (key === waitingKey(version) ? null : key));
    }
  };
  const busy = Boolean(open) && sending === waitingKey(open);

  if (!waiting || waiting.length === 0) return null;
  return (
    <Card className={className} data-testid="emergency-care-clause-approvals-card">
      <h3 className="font-display text-2xl text-equine-ivory mb-1">Emergency care clause to approve</h3>
      <p className="text-sm text-equine-inkMuted mb-3">
        What your barn or trainer may do for your horses in an emergency when you can't be reached. Read it and approve it.
      </p>
      <ul className="space-y-2">
        {waiting.map((v) => (
          <li key={waitingKey(v)} className="flex items-center justify-between gap-3" data-testid={`emergency-care-clause-waiting-${waitingKey(v)}`}>
            <span className="text-[15px] text-equine-ivory">{whose(v)}, version {v.version}{forChild(v) ? `, for ${childName(v)}` : ""}</span>
            <button type="button" className="btn-secondary text-sm !py-2 !px-3" onClick={() => { setOpen(v); setTicked(false); setError(""); }}
              data-testid={`emergency-care-clause-read-${waitingKey(v)}`}>Read and approve</button>
          </li>
        ))}
      </ul>
      {open && (
        <AlertDialog open onOpenChange={() => {}}>
          <AlertDialogContent onEscapeKeyDown={(e) => { e.preventDefault(); close(); }} data-testid="emergency-care-clause-dialog"
            className="bg-equine-black border border-equine-hairline text-equine-ivory max-w-2xl max-h-[90vh] flex flex-col rounded-xl">
            <AlertDialogTitle className="font-display text-2xl text-equine-ivory">{whose(open)}: {open.title}</AlertDialogTitle>
            {forChild(open) && (
              <p className="text-[15px] text-equine-ivory" data-testid="emergency-care-clause-for">You are approving this for {childName(open)}.</p>
            )}
            <AlertDialogDescription asChild>
              <div className="overflow-y-auto space-y-3 text-[15px] leading-relaxed text-equine-ivory pr-1" data-testid="emergency-care-clause-text">
                {open.paragraphs.map((p, i) => <p key={i}>{p}</p>)}
              </div>
            </AlertDialogDescription>
            <label className="flex items-start gap-3 text-[15px] text-equine-ivory cursor-pointer">
              <input type="checkbox" checked={ticked} disabled={busy} onChange={(e) => setTicked(e.target.checked)}
                className="mt-1" data-testid="emergency-care-clause-box" />
              <span>{APPROVE_BOX}</span>
            </label>
            {error && <p role="alert" className="text-[14px] text-equine-clay" data-testid="emergency-care-clause-error">{error}</p>}
            <div className="flex flex-col-reverse sm:flex-row sm:justify-end gap-2">
              <button type="button" className="btn-secondary" onClick={close} data-testid="emergency-care-clause-close">Close</button>
              <button type="button" className="btn-primary disabled:opacity-50" onClick={approve} disabled={!ticked || busy}
                data-testid="emergency-care-clause-approve">{busy ? "Saving…" : "Approve"}</button>
            </div>
          </AlertDialogContent>
        </AlertDialog>
      )}
    </Card>
  );
}
