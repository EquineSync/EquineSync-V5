// #1597: on a horse owner's and a guardian's dashboard, the emergency veterinary care clauses their barn or trainer
// asks them to approve. Each opens with every word of that version; the box must be ticked before Approve. A version
// that changed since it was opened is read again. Renders nothing when switched off, when nothing is waiting, and
// while the read hasn't answered or failed: it is a request, and the barn or trainer sees who has approved.
import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Card } from "./Primitives";
import { AlertDialog, AlertDialogContent, AlertDialogDescription, AlertDialogTitle } from "./ui/alert-dialog";
import { APPROVAL_UNCONFIRMED, approveClause, clauseChanged, noAnswer, readToApprove, refusalOf } from "../lib/emergencyCareClause";

export const APPROVE_BOX = "I have read this clause and approve it.";
export const CLAUSE_CHANGED = "This clause has changed since you opened it. Please read it again.";

const whose = (v) => (v.party === "trainer" ? `${v.party_name || "Your trainer"} (trainer)` : v.party_name || "Your barn");

export default function EmergencyCareClauseApprovals({ className = "max-w-6xl mx-auto mb-8" }) {
  const [waiting, setWaiting] = useState(null);
  const [open, setOpen] = useState(null);
  const [ticked, setTicked] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(() => readToApprove()
    .then((rows) => setWaiting(Array.isArray(rows) ? rows : null))
    .catch(() => setWaiting(null)), []);
  useEffect(() => { load(); }, [load]);

  const close = () => { setOpen(null); setTicked(false); setError(""); };
  const approve = async () => {
    if (!open || !ticked || sending) return;
    setSending(true); setError("");
    try {
      const rows = await approveClause(open);
      setWaiting(Array.isArray(rows) ? rows : []);
      toast.success(`You approved ${whose(open)}'s emergency care clause.`);
      close();
    } catch (err) {
      if (clauseChanged(err)) {
        setError(CLAUSE_CHANGED); setTicked(false);
        const rows = await readToApprove().catch(() => null);
        if (Array.isArray(rows)) {
          setWaiting(rows);
          const again = rows.find((v) => v.party === open.party && v.party_id === open.party_id);
          setOpen(again || null);
        }
      } else {
        setError(noAnswer(err) ? APPROVAL_UNCONFIRMED : refusalOf(err, "Your approval was not recorded."));
      }
    } finally {
      setSending(false);
    }
  };

  if (!waiting || waiting.length === 0) return null;
  return (
    <Card className={className} data-testid="emergency-care-clause-approvals-card">
      <h3 className="font-display text-2xl text-equine-ivory mb-1">Emergency care clause to approve</h3>
      <p className="text-sm text-equine-inkMuted mb-3">
        What your barn or trainer may do for your horses in an emergency when you can't be reached. Read it and approve it.
      </p>
      <ul className="space-y-2">
        {waiting.map((v) => (
          <li key={v.id} className="flex items-center justify-between gap-3" data-testid={`emergency-care-clause-waiting-${v.id}`}>
            <span className="text-[15px] text-equine-ivory">{whose(v)}, version {v.version}</span>
            <button type="button" className="btn-secondary text-sm !py-2 !px-3" onClick={() => { setOpen(v); setTicked(false); setError(""); }}
              data-testid={`emergency-care-clause-read-${v.id}`}>Read and approve</button>
          </li>
        ))}
      </ul>
      {open && (
        <AlertDialog open onOpenChange={() => {}}>
          <AlertDialogContent onEscapeKeyDown={(e) => { e.preventDefault(); close(); }} data-testid="emergency-care-clause-dialog"
            className="bg-equine-black border border-equine-hairline text-equine-ivory max-w-2xl max-h-[90vh] flex flex-col rounded-xl">
            <AlertDialogTitle className="font-display text-2xl text-equine-ivory">{whose(open)}: {open.title}</AlertDialogTitle>
            <AlertDialogDescription asChild>
              <div className="overflow-y-auto space-y-3 text-[15px] leading-relaxed text-equine-ivory pr-1" data-testid="emergency-care-clause-text">
                {open.paragraphs.map((p, i) => <p key={i}>{p}</p>)}
              </div>
            </AlertDialogDescription>
            <label className="flex items-start gap-3 text-[15px] text-equine-ivory cursor-pointer">
              <input type="checkbox" checked={ticked} disabled={sending} onChange={(e) => setTicked(e.target.checked)}
                className="mt-1" data-testid="emergency-care-clause-box" />
              <span>{APPROVE_BOX}</span>
            </label>
            {error && <p role="alert" className="text-[14px] text-equine-clay" data-testid="emergency-care-clause-error">{error}</p>}
            <div className="flex flex-col-reverse sm:flex-row sm:justify-end gap-2">
              <button type="button" className="btn-secondary" onClick={close} data-testid="emergency-care-clause-close">Close</button>
              <button type="button" className="btn-primary disabled:opacity-50" onClick={approve} disabled={!ticked || sending}
                data-testid="emergency-care-clause-approve">{sending ? "Saving…" : "Approve"}</button>
            </div>
          </AlertDialogContent>
        </AlertDialog>
      )}
    </Card>
  );
}
