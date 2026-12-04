// Shared words and ids for the rider-health screens (FF-48-R005): RiderHealth.jsx and RiderHealthRide.jsx.

export const TYPES = [
  { key: "workout", label: "Ride sessions", detail: "When a ride starts and stops, and any pauses." },
  { key: "heart_rate", label: "Heart rate", detail: "Beats per minute during a ride." },
  { key: "active_energy", label: "Active energy", detail: "Calories burned during a ride." },
];
export const LABEL = Object.fromEntries(TYPES.map((t) => [t.key, t.label]));

// A fresh 32-hex request id: every rider-health write is idempotent by it (core/rider_health.py).
export function newRequestId() {
  try {
    if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID().replace(/-/g, "");
  } catch { /* older browsers fall through */ }
  return `${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`.padEnd(32, "0").slice(0, 32);
}

export function duration(seconds) {
  if (seconds == null) return "length not recorded";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  if (h) return `${h} h ${m} min`;
  if (m) return s ? `${m} min ${s} s` : `${m} min`;
  return `${s} s`;
}

export function secondsBetween(from, to) {
  if (!from || !to) return null;
  return Math.max(0, Math.round((new Date(to) - new Date(from)) / 1000));
}

export function gapWords(gap) {
  return `${duration(secondsBetween(gap.from, gap.to))} not recorded`;
}

export function readingWords(n) {
  return `${n} ${n === 1 ? "reading" : "readings"}`;
}

export function deviceName(device) {
  return device === "apple_watch" ? "Apple Watch" : device === "iphone" ? "iPhone" : "device";
}

export function listWords(items) {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}
