// Counts of this device's queued offline writes that are not settled yet:
// waiting or sending, failed, and held for review.
import { useEffect, useState } from "react";
import { subscribe } from "../lib/writeQueue";

const count = (items, ...states) => items.filter((x) => states.includes(x.state)).length;

export default function useWriteQueueStatus() {
  const [status, setStatus] = useState({ unsent: 0, failed: 0, held: 0 });
  useEffect(() => subscribe((items) => {
    const list = Array.isArray(items) ? items : [];
    setStatus({ unsent: count(list, "queued", "syncing"), failed: count(list, "failed"), held: count(list, "held") });
  }), []);
  return status;
}
