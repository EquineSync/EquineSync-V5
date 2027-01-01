import React, { useEffect, useState } from "react";
import { api } from "../lib/api";

const messages = {
  available: "Allowance available for this lesson.",
  exhausted: "Insufficient allowance for this lesson.",
  unavailable: "Allowance estimate unavailable.",
};

export default function LessonDraftEstimate({ draft, capture, requestConfig }) {
  const [status, setStatus] = useState(null);
  useEffect(() => {
    const current = capture();
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const reply = await api.post("/lessons/allowance-preview", JSON.parse(draft), {
          ...requestConfig, signal: controller.signal,
        });
        if (current() && !controller.signal.aborted) setStatus(reply.data?.allowance_preview?.status);
      } catch (error) {
        if (!current() || controller.signal.aborted) return;
        const code = error.response?.status;
        setStatus(!code || code >= 500 ? "unavailable" : null);
      }
    }, 200);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [draft, capture, requestConfig]);
  return Object.hasOwn(messages, status)
    ? <p role="status" className="text-sm text-equine-inkMuted">{messages[status]}</p>
    : null;
}
