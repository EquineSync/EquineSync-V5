import { useEffect, useState } from "react";

// Reliability R1 (lead, 13 Nov 2026): invitation mail to a typed address is capped per day. The server sends only a
// wait (Retry-After, in seconds) or an instant (an invitation row's mail_available_at); the time is formatted here,
// in the person's own zone. The server's refusal ends with LATER, which is replaced by the time when the wait is known.
const LATER = " You can send more later.";

export function localTime(instant, now = new Date()) {
  const at = instant instanceof Date ? instant : new Date(instant);
  if (Number.isNaN(at.getTime())) return null;
  const time = at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return at.toDateString() === now.toDateString() ? time : `${at.toLocaleDateString([], { weekday: "short" })} ${time}`;
}

export function waitSeconds(failure) {
  const response = failure?.response;
  const header = Number(response?.headers?.["retry-after"]);
  if (Number.isFinite(header) && header > 0) return header;
  const body = Number(response?.data?.detail?.retry_after_seconds);
  return Number.isFinite(body) && body > 0 ? body : null;
}

// The words for a refused invitation mail, or null for anything else (the caller keeps its own words).
export function inviteLimitWords(failure, now = new Date()) {
  const response = failure?.response;
  if (response?.status !== 429) return null;
  const detail = response?.data?.detail;
  const message = typeof detail === "string" ? detail : detail?.message;
  if (typeof message !== "string" || !message.endsWith(LATER)) return null;
  const seconds = waitSeconds(failure);
  const when = seconds ? localTime(new Date(now.getTime() + seconds * 1000), now) : null;
  return when ? `${message.slice(0, -LATER.length)} You can send more after ${when}.` : message;
}

// Beside a pending invitation whose address has had its mail for today: when it can be sent again, else null.
export function sendAgainNote(instant, now = new Date()) {
  if (!instant) return null;
  const at = new Date(instant);
  if (Number.isNaN(at.getTime()) || at <= now) return null;
  return `You can send again after ${localTime(at, now)}.`;
}

// Re-render once the earliest of these instants (still ahead) arrives, so a held "Send again" opens on its own and its
// note goes, without a reload. One timer at a time, for the soonest; a later one is scheduled after it fires.
export function useRecheckAt(instants) {
  const [tick, setTick] = useState(0);
  const key = (instants || []).filter(Boolean).join("|");
  useEffect(() => {
    const now = Date.now();
    const next = key.split("|").map(i => new Date(i).getTime()).filter(t => Number.isFinite(t) && t > now).sort((a, b) => a - b)[0];
    if (!next) return undefined;
    const id = setTimeout(() => setTick(n => n + 1), Math.min(next - now + 250, 2147483647));
    return () => clearTimeout(id);
  }, [key, tick]);
}
