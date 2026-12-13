// FF-28-R009: what happened for each person a message names, for its sender
// and the barn's management. Each state is shown on its own (can read it in
// EquineSync, notice, acknowledged); a person the message did not reach comes
// with what the sender can do. Nothing here says "delivered".
import React, { useState } from "react";
import { api, fmtDate } from "../lib/api";

const IN_APP = {
  available: "Can read it in EquineSync",
  not_available: "May not be able to read it here",
  guardian_instead: "Guardian receives it instead",
};
const NOTICE = { notified: "Notice sent", not_notified_preference: "Notices turned off" };
// FF-28-R009 PR 2 (COMMS_FEATURES=message_ack_required): a message that asked counts the people who can read it here.
const ASKED = {
  outstanding: "Acknowledgment outstanding",
  not_counted: "Not counted among those asked",
};

export default function MessageOutcomes({ messageId, requestContext, testId }) {
  const [open, setOpen] = useState(false);
  const [state, setState] = useState({ status: "idle", view: null });
  const panelId = `${testId}-panel`;
  const toggle = async () => {
    const next = !open;
    setOpen(next);
    if (!next || state.status === "loading") return;
    setState({ status: "loading", view: null });
    try {
      const r = await api.get(`/messages/${encodeURIComponent(messageId)}/outcomes`, requestContext);
      setState({ status: "ready", view: r.data });
    } catch {
      setState({ status: "unavailable", view: null });
    }
  };
  const view = state.view;
  const counts = view?.counts;
  return (
    <div className="mt-2" data-testid={testId}>
      <button type="button" className="text-[12px] underline" aria-expanded={open} aria-controls={panelId} onClick={toggle}
        data-testid={`${testId}-toggle`}>Recipients</button>
      {open && (
        <div id={panelId} className="mt-2 rounded-lg border border-equine-silver/15 p-3 text-[12.5px] space-y-2" role="region" aria-label="Recipients">
          {state.status === "loading" && <p>Checking each recipient…</p>}
          {state.status === "unavailable" && <p role="status">Recipient details are not available here.</p>}
          {state.status === "ready" && !view.recorded && (
            <p data-testid={`${testId}-scope`}>{view.scope_note || "Recipient details are not available for this message."}</p>
          )}
          {state.status === "ready" && view.recorded && (
            <>
              <p data-testid={`${testId}-counts`}>
                {counts.available} of {counts.recipients} can read it in EquineSync
                {counts.not_available > 0 && ` · ${counts.not_available} may not be able to read it here`}
                {counts.guardian_instead > 0 && ` · ${counts.guardian_instead} through their guardian`}
                {` · ${counts.notified} notice${counts.notified === 1 ? "" : "s"} sent`}
                {counts.not_notified > 0 && ` · ${counts.not_notified} with notices off`}
                {!view.acknowledgment ? ` · ${counts.acknowledged} acknowledged`
                  : view.acknowledgment.requested === 0 ? " · No one it names is counted as asked"
                  : ` · ${view.acknowledgment.acknowledged} of ${view.acknowledgment.requested} asked ${view.acknowledgment.acknowledged === 1 ? "has" : "have"} acknowledged · ${view.acknowledgment.outstanding} outstanding`}
              </p>
              <ul className="space-y-1.5">
                {view.recipients.map((row) => (
                  <li key={row.key} data-testid={`${testId}-row-${row.key}`}>
                    <span className="font-medium">{row.name}</span>
                    {": "}{IN_APP[row.in_app] || row.in_app}
                    {row.notice && ` · ${NOTICE[row.notice] || row.notice}`}
                    {row.acknowledged_at ? ` · Acknowledged ${fmtDate(row.acknowledged_at)}${row.acknowledgment === "not_counted" ? ` · ${ASKED.not_counted}` : ""}`
                      : ASKED[row.acknowledgment] ? ` · ${ASKED[row.acknowledgment]}`
                      : row.in_app === "available" ? " · Not yet acknowledged" : ""}
                    {(row.actions || []).map((action) => <div key={action} className="text-equine-inkMuted">{action}</div>)}
                  </li>
                ))}
              </ul>
              <p className="text-equine-inkMuted">{view.channels_note}</p>
            </>
          )}
        </div>
      )}
    </div>
  );
}
