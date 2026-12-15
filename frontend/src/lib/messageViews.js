import { useCallback, useEffect, useState } from "react";
import { api } from "./api";

// FF-28-R001 PR 1 (COMMS_FEATURES=messages_navigation): which Messages views the server offers this reader ("all",
// "drafts"). Asked once per account and barn per page load. The server's 404 (the switch off), 403 or 402 (the paywall
// gate) is remembered as none until the account is read again: AuthContext.refreshMe clears what was remembered whenever
// it replaces the signed-in account, and every mounted screen asks again, so a payment made in this page load
// (useRefreshWhenPaid) or an adult date of birth entered (RiderBirthdatePrompt) reaches the menu without a reload (the
// lead, #1990 comment 7695930712). That ask is quiet: a screen keeps what it shows until the answer comes, and keeps it
// if the ask fails, so a page already showing (Unread, Drafts) isn't unmounted while it is asked. Any other failure is
// not remembered: the next ask tries again, and an answer it gets reaches every screen that is showing that account's
// views (the menu stays mounted across pages, so it hears the Drafts page's Retry).
const asked = new Map();
const listeners = new Set();
const resets = new Set();   // each mounted useMessageViews, asked again when what was remembered is cleared

export const messageViewsKey = (user, barn) => JSON.stringify([user.id, barn || null, user.role || null]);

// Resolves to the list of views (empty for none), or null when the server could not be asked.
export function messageViews(key) {
  if (!asked.has(key)) {
    asked.set(key, Promise.resolve()
      .then(() => api.get("/messages/views"))
      .then((response) => (Array.isArray(response?.data?.views) ? response.data.views : []))
      .catch((error) => {
        const status = error?.response?.status;
        if (status === 404 || status === 403 || status === 402) return [];
        asked.delete(key);
        return null;
      })
      .then((views) => {
        if (views !== null) listeners.forEach((heard) => heard(key));
        return views;
      }));
  }
  return asked.get(key);
}

export function resetMessageViews() {
  asked.clear();
  resets.forEach((again) => again());
}

// The views offered to `user` in `barn`: { phase: "asking" | "known" | "failed", views, retry }. `views` is a list,
// empty until known; a failure counts as none, and `retry` asks again, as does coming back to the window after one.
export function useMessageViews(user, barn, enabled = true) {
  const key = enabled && user?.id ? messageViewsKey(user, barn) : null;
  const [answer, setAnswer] = useState({ key: null, views: null, attempt: 0 });
  // `quiet`: asked again because what was remembered was cleared, not by Retry. What is shown stays until that answer
  // comes, and stays if it fails, so a reply being written on Unread isn't unmounted (CodeRabbit on #1995).
  const [ask, setAsk] = useState({ attempt: 0, quiet: false });
  const { attempt, quiet } = ask;
  useEffect(() => {
    if (!key) return undefined;
    let live = true;
    messageViews(key).then((views) => {
      if (!live) return;
      // A quiet ask that fails keeps what is shown; any other answer replaces it.
      setAnswer((now) => (quiet && views === null && now.key === key ? { ...now, attempt } : { key, views, attempt }));
    });
    return () => { live = false; };
  }, [key, attempt, quiet]);
  // An answer got elsewhere for this account replaces a failure shown here.
  useEffect(() => {
    if (!key) return undefined;
    const heard = (answered) => { if (answered === key) messageViews(key).then((views) => setAnswer((now) => (
      now.key === key && now.views === null && views !== null ? { key, views, attempt: now.attempt } : now))); };
    listeners.add(heard);
    return () => { listeners.delete(heard); };
  }, [key]);
  const retry = useCallback(() => setAsk(({ attempt: n }) => ({ attempt: n + 1, quiet: false })), []);
  // Cleared (the account read again), ask again, even after a remembered none, quietly.
  const again = useCallback(() => setAsk(({ attempt: n }) => ({ attempt: n + 1, quiet: true })), []);
  useEffect(() => {
    resets.add(again);
    return () => { resets.delete(again); };
  }, [again]);
  // After a failure, coming back to the window asks again (the menu stays mounted, and hides the Drafts page's Retry).
  const failed = Boolean(key) && answer.key === key && answer.attempt === attempt && answer.views === null;
  useEffect(() => {
    if (!failed) return undefined;
    window.addEventListener("focus", retry);
    return () => window.removeEventListener("focus", retry);
  }, [failed, retry]);
  if (!key) return { phase: "known", views: [], retry };
  if (answer.key !== key || (answer.attempt !== attempt && !quiet)) return { phase: "asking", views: [], retry };
  return answer.views === null ? { phase: "failed", views: [], retry } : { phase: "known", views: answer.views, retry };
}

// FF-28-R001 Unread: a conversation's batch of opens (each resolving to whether it was recorded) is waited on for at
// most this long, so one open that never answers doesn't hold back reading Unread again for those that were recorded.
// `refresh` runs once per batch: when the batch settles within the wait with any open recorded, or else on the first
// open recorded later.
export const OPEN_WAIT_MS = 15000;
export function withinOpenWait(post, ms = OPEN_WAIT_MS) {
  let timer;
  const late = new Promise((resolve) => { timer = setTimeout(() => resolve(false), ms); });
  return Promise.race([post, late]).finally(() => clearTimeout(timer));
}
export function afterOpens(posts, refresh, ms = OPEN_WAIT_MS) {
  let done = false;
  const once = () => { if (!done) { done = true; refresh(); } };
  Promise.all(posts.map((post) => withinOpenWait(post, ms))).then((recorded) => {
    if (recorded.some(Boolean)) once();
    else posts.forEach((post) => post.then((ok) => { if (ok) once(); }));
  });
}
