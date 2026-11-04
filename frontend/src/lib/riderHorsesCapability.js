import { useEffect, useState } from "react";
import { api } from "./api";
import { useAuth } from "../context/AuthContext";
import { registerRecoveryLifecycle } from "./recoveryLifecycle";

// A rider who owns a horse has My Horses in their menu. The server says which horses are theirs: its list also holds
// horses they ride or lease, so only one marked owned counts, and a rider who owns nothing sees no change. Asked once per
// signed-in person and barn, and forgotten at sign-out; a failed read is asked again (the phone drawer remounts the sidebar).
export const RIDER_HORSES_ITEM = { to: "/my-horses", label: "My Horses", icon: "heart", end: true };

let pending = null;
let pendingFor = null;

export function riderOwnsHorse(who = null) {
  if (pendingFor !== who) { pending = null; pendingFor = who; }
  if (!pending) {
    const asked = Promise.resolve()
      .then(() => api.get("/owner/horses"))
      .then((response) => Array.isArray(response?.data?.items) && response.data.items.some((horse) => horse?.owned === true || horse?.guarded === true))
      .catch(() => { if (pending === asked) pending = null; return false; });
    pending = asked;
  }
  return pending;
}

export function resetRiderOwnsHorse() {
  pending = null;
  pendingFor = null;
  return true;
}
registerRecoveryLifecycle({ seal: async () => resetRiderOwnsHorse() });

export function useRiderOwnsHorse(enabled = true) {
  const auth = useAuth();
  const who = auth?.user ? `${auth.user.id}:${auth.user.barn_id || ""}:${auth.user.role || ""}` : null;
  const [owns, setOwns] = useState(false);
  useEffect(() => {
    if (!enabled) { setOwns(false); return undefined; }
    let live = true;
    riderOwnsHorse(who).then((value) => { if (live) setOwns(value); });
    return () => { live = false; };
  }, [enabled, who]);
  return owns;
}

export function withRiderHorses(sections, owns) {
  if (!owns || !sections.length) return sections;
  const [first, ...rest] = sections;
  return [{ ...first, items: [first.items[0], RIDER_HORSES_ITEM, ...first.items.slice(1)] }, ...rest];
}
