// FF-01-R006 clause 4: a person's own order for a dashboard's cards. PUT /account/dashboard-order keeps it on the
// person's account, so every device they sign in on uses it, and /auth/me returns it as dashboard_order.
//
// Display only. orderCards rearranges the cards a dashboard already renders for the person's role, and never adds
// one: a saved key the dashboard doesn't render is ignored, and a card the saved order doesn't name follows in its
// starting place. So a saved order can't show a card, a link or an action the role's own conditions leave out.
import { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { api } from "./api";

// The dashboards a person may arrange: routes/account.py DASHBOARD_ORDER_KINDS.
export const ARRANGEABLE_DASHBOARDS = ["owner", "guardian", "rider"];

export function orderCards(cards, saved) {
  const byKey = new Map(cards.map((card) => [card.key, card]));
  const named = [];
  for (const key of Array.isArray(saved) ? saved : []) {
    if (byKey.has(key) && !named.includes(key)) named.push(key);
  }
  return [...named.map((key) => byKey.get(key)), ...cards.filter((card) => !named.includes(card.key))];
}

// The keys with `key` moved one place (step -1 up, +1 down), or null when it can't move that way.
export function moveKey(keys, key, step) {
  const from = keys.indexOf(key);
  const to = from + step;
  if (from < 0 || to < 0 || to >= keys.length) return null;
  const next = [...keys];
  [next[from], next[to]] = [next[to], next[from]];
  return next;
}

export const ORDER_NOT_SAVED = "Your card order was not saved. Try again.";

export function useCardOrder(dashboard, cards) {
  const { user, refreshMe } = useAuth();
  const saved = user?.dashboard_order?.[dashboard];
  // The order on screen once a move is made, until the account answers with it. A failed save puts the cards back.
  const [shown, setShown] = useState(null);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  useEffect(() => { setShown(null); }, [user?.id]);   // another person signing in on this device never sees this order

  const ordered = orderCards(cards, shown ?? saved);
  const keys = ordered.map((card) => card.key);

  const save = useCallback(async (next) => {
    const before = shown;
    setShown(next); setSaving(true); setFailed(false);
    try {
      await api.put("/account/dashboard-order", { dashboard, order: next });
      // The account answered with the order it keeps: the screen follows it from now on, so an order the person
      // saves later on another device shows here once the account is read again. With no answer (refreshMe gives
      // null), the screen keeps the order just saved.
      const fresh = await refreshMe?.();
      if (fresh && live.current) setShown(null);
    } catch {
      if (live.current) { setShown(before); setFailed(true); }
    } finally {
      if (live.current) setSaving(false);
    }
  }, [dashboard, refreshMe, shown]);

  const move = (key, step) => {
    const next = moveKey(keys, key, step);
    if (next && !saving) save(next);
  };
  const reset = () => { if (!saving) save([]); };
  const arranged = Array.isArray(shown ?? saved) && (shown ?? saved).length > 0;

  return { ordered, move, reset, saving, failed, arranged };
}
