import React, { useEffect, useState } from "react";
import { api } from "../lib/api";

const labels = {
  delivered: "Delivered to the requester.",
  guardian_only: "Delivered to the guardian only.",
  not_sent: "No eligible notice was sent.",
  off: "Arena notices were off.",
  failed: "Delivery failed.",
  unknown: "Delivery is unconfirmed.",
};

export default function ArenaDecisionNotice({ adapter, action, result }) {
  const [state, setState] = useState("unknown");
  const [check, setCheck] = useState(0);
  const [canRetry, setCanRetry] = useState(false);
  const path = "/arena-decision-notices/" + [adapter, action, result.notice_operation_id].map(encodeURIComponent).join("/");
  useEffect(() => {
    let current = true;
    setCanRetry(false);
    setState("unknown");
    api.get(path).then(({ data }) => {
      if (current && data.id === result.id && data.status === result.status) {
        setState(data.notice_status);
        setCanRetry(data.notice_status === "failed" && data.retry_available === true);
      }
    }).catch(() => { if (current) setState("unknown"); });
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

  return <div className="px-3 py-2 text-sm">
    <p role="status">Request {result.status}. In-app notice: {labels[state] || labels.unknown}</p>
    <button type="button" className="underline" onClick={() => setCheck(n => n + 1)}>Check notice status</button>
    {canRetry && <button type="button" className="ml-3 underline" onClick={retry}>Retry failed notice</button>}
  </div>;
}
