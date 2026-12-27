import React, { useEffect, useState } from "react";
import { api } from "../lib/api";

// Each status here says arena notices were on for the decision, and so does "unknown": the server answers a notice
// read only while notices are on (404 otherwise). Until a read returns one of them, nothing shows, so with notices off
// (a refused or failed read, or no answer yet) the decision screens look as they did before.
const labels = {
  delivered: "Delivered to the requester.",
  guardian_only: "Delivered to the guardian only.",
  not_sent: "No eligible notice was sent.",
  failed: "Delivery failed.",
};
const UNCONFIRMED = "Delivery is unconfirmed.";
const wasOn = status => Object.prototype.hasOwnProperty.call(labels, status);

export default function ArenaDecisionNotice({ adapter, action, result }) {
  // null until notices are known to have been on; then a status from labels, or "unknown" when a later read fails.
  const [state, setState] = useState(null);
  const [check, setCheck] = useState(0);
  const [canRetry, setCanRetry] = useState(false);
  const path = "/arena-decision-notices/" + [adapter, action, result.notice_operation_id].map(encodeURIComponent).join("/");
  useEffect(() => {
    let current = true;
    setCanRetry(false);
    api.get(path).then(({ data }) => {
      if (current && data.id === result.id && data.status === result.status) {
        const status = data.notice_status;
        setState(known => (status === "off" ? null : wasOn(status) || status === "unknown" ? status : known && "unknown"));
        setCanRetry(status === "failed" && data.retry_available === true);
      }
    }).catch(() => { if (current) setState(known => known && "unknown"); });
    return () => { current = false; };
  }, [path, result, check]);

  const retry = async () => {
    setCanRetry(false);
    setState("unknown");
    try {
      await api.post(path + "/retry");
    } catch {
      // A lost reply may follow a successful attempt. Read its receipt again.
    } finally {
      setCheck(n => n + 1);
    }
  };

  if (!state) return null;
  return <div className="px-3 py-2 text-sm">
    <p role="status">Request {result.status}. In-app notice: {labels[state] || UNCONFIRMED}</p>
    <button type="button" className="underline" onClick={() => setCheck(n => n + 1)}>Check Notice Status</button>
    {canRetry && <button type="button" className="ml-3 underline" onClick={retry}>Retry Failed Notice</button>}
  </div>;
}
