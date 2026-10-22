import { useCallback, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn } from "../lib/api";

// Local UI admission only. This value is never a server source-CAS or receipt.
export const feedInstructionBinding = (task, user, barn) => JSON.stringify([
  user?.id, barn, user?.role, user?.platform_role, task.id,
  task.updated_at, task.template_id, task.linked_horse_ids, task.payload,
]);

export default function useFeedInstructionReview(task) {
  const { user } = useAuth() || {};
  const barn = activeBarn.get() || user?.barn_id || user?.primary_barn_id;
  const binding = feedInstructionBinding(task, user, barn);
  const [reviewed, setReviewed] = useState(null);
  const ready = task.category !== "feed" || reviewed === binding;
  const live = useRef({ binding, ready }); live.current = { binding, ready };
  const update = useCallback(state => {
    if (state.binding !== live.current.binding) return;
    // Refresh/denial withdraws admission before any awaited read or render.
    live.current.ready = state.ready === true;
    setReviewed(state.ready === true ? state.binding : null);
  }, []);
  const capture = useCallback(() => {
    const source = live.current.binding;
    return () => live.current.binding === source && live.current.ready;
  }, []);
  return { binding, ready, update, capture };
}
