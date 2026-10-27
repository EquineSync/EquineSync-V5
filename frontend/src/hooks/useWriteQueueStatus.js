// Counts of this device's queued offline writes that are not settled yet:
// waiting or sending, failed, and held for review. The queue is read
// directly, on the first render and on every change: an unreadable queue
// (storage unavailable, a corrupt record) or an unexpected shape is unknown,
// reported as NaN, never as zero.
import { useEffect, useState } from "react";
import { load, subscribe } from "../lib/writeQueue";

const UNKNOWN = Object.freeze({ unsent: NaN, failed: NaN, held: NaN });
const count = (items, ...states) => items.filter((x) => states.includes(x?.state)).length;

export function readWriteQueueStatus() {
  try {
    const items = load();
    if (!Array.isArray(items)) return UNKNOWN;
    return { unsent: count(items, "queued", "syncing"), failed: count(items, "failed"), held: count(items, "held") };
  } catch {
    return UNKNOWN;
  }
}

export default function useWriteQueueStatus() {
  const [status, setStatus] = useState(readWriteQueueStatus);
  useEffect(() => subscribe(() => setStatus(readWriteQueueStatus())), []);
  return status;
}
