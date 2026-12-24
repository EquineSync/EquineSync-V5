import React from "react";
import { fmtDate } from "../../lib/api";
import { StatusPill } from "../../components/Primitives";
import { APPEAL_STATUS, APPEAL_WORDS, labelOf } from "./directoryShared";

// FF-27-R011: the appeal parts a provider sees on their listing card and a writer sees with their review. Who decided is
// never shown (core/provider_directory.py _appellant_view): the sender sees the outcome and its reason.
const SMALL = "text-sm text-equine-inkMuted";
const FIELD = "w-full rounded-lg border border-equine-hairline bg-transparent px-3 py-2 text-sm text-equine-ink";

// An appeal as the server sends it to its sender: anything else is left out rather than shown half.
export const appealShape = (appeal) => Boolean(appeal) && typeof appeal === "object" && typeof appeal.status === "string";

export function AppealStatus({ appeal, kind, testid }) {
  const [tone, words] = labelOf(APPEAL_STATUS, appeal.status);
  const decision = appeal.decision && typeof appeal.decision === "object" ? appeal.decision : null;
  const said = APPEAL_WORDS[kind]?.[appeal.status];
  return (
    <div className="mt-2 border-t border-equine-hairline pt-2" data-testid={testid}>
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <span className="text-sm text-equine-ink">Your appeal{appeal.sent_at ? `, sent ${fmtDate(appeal.sent_at)}` : ""}</span>
        <StatusPill tone={tone}>{words}</StatusPill>
      </div>
      {typeof appeal.text === "string" && appeal.text.trim() && (
        <p className="text-sm text-equine-ink mt-1 break-words whitespace-pre-wrap">{appeal.text}</p>
      )}
      {said && <p className={`${SMALL} mt-1`}>{said}</p>}
      {typeof decision?.reason === "string" && decision.reason.trim() && (
        <p className={`${SMALL} mt-1 break-words`} data-testid={`${testid}-reason`}>
          Why{decision.at ? ` (decided ${fmtDate(decision.at)})` : ""}: {decision.reason}
        </p>
      )}
    </div>
  );
}

// `working`: any write of the screen is out, so nothing here can be pressed; `sending`: this appeal is the one out.
export function AppealForm({ rules, text, onText, onSend, onCancel, working, sending, notice, testid }) {
  return (
    <form onSubmit={onSend} className="grid gap-2 mt-2" data-testid={testid}>
      <p className={SMALL}>{rules}</p>
      <label className={SMALL}>Your appeal
        <textarea className={FIELD} rows={3} maxLength={2000} disabled={working} value={text}
          onChange={(event) => onText(event.target.value)} />
      </label>
      {notice && <p className="text-sm text-equine-clay" role="status" data-testid={`${testid}-notice`}>{notice}</p>}
      <div className="flex gap-3 items-center">
        <button type="submit" className="btn-primary" disabled={!text.trim() || working} data-testid={`${testid}-send`}>
          {sending ? "Sending..." : "Send Appeal"}
        </button>
        <button type="button" className="text-sm underline text-equine-inkMuted" disabled={working} onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}
