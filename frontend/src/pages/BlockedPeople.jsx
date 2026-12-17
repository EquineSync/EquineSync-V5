// FF-28-R008: the people you've blocked in your active barn, under Settings (Identity's answer on #1672, 7733470436).
// Each row says who, when, and in words whether the block applies now; Unblock removes it. Blocks are per barn, so the
// page names the barn it lists (the read's `barn`), and says when the list shows only the most recent (`complete:
// false`). Blocking itself starts from a message you received, in Messages. Every call is on
// core/contact_block_routes.py, which answers 404 while COMMS_FEATURES has no contact_blocks, and 403 for an account
// that isn't an adult's.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api, fmtDate } from "../lib/api";
import { isMinorAccount, riderAgeUnknown } from "../lib/billingAccess";
import { Card, PageHeader, StatusPill } from "../components/Primitives";

const LISTED = 500;   // the most blocks one read lists (core/contact_block_routes.LISTED)
const ADULTS_ONLY = "Blocking is available to adult accounts.";
const NOT_HERE = "Blocking isn't available here.";

const wordsOf = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (detail && typeof detail === "object" && detail.message) return detail.message;
  return typeof detail === "string" ? detail : fallback;
};

export default function BlockedPeople() {
  const { user } = useAuth();
  const adult = Boolean(user) && !isMinorAccount(user) && !riderAgeUnknown(user);
  const [list, setList] = useState(null);           // { blocks, complete, barn }
  const [refusal, setRefusal] = useState(null);     // the server's 404 or 403, in words
  const [loadError, setLoadError] = useState(null);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const sending = useRef(false);
  const noticeRef = useRef(null);
  // Marked live on every setup, so StrictMode's replayed effects (src/index.js) leave it live (CodeRabbit on #2071).
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);
  // Only the newest read is shown: an older one answering late (the one StrictMode's replay made obsolete, say) is
  // dropped.
  const newest = useRef(0);

  const read = useCallback(async () => {
    const mine = ++newest.current;
    try {
      const { data } = await api.get("/contact-blocks");
      if (!live.current || mine !== newest.current) return;
      setList({ blocks: data?.blocks || [], complete: data?.complete !== false, barn: data?.barn || "this barn" });
      setRefusal(null);
      setLoadError(null);
    } catch (err) {
      if (!live.current || mine !== newest.current) return;
      const status = err?.response?.status;
      if (status === 404) setRefusal(NOT_HERE);
      else if (status === 403) setRefusal(wordsOf(err, ADULTS_ONLY));
      else setLoadError("Your blocked list couldn't be loaded.");
    }
  }, []);
  // Not an adult's account now: nothing is read. An account that becomes one here (a rider recording an adult
  // birthdate in place) reads the list then (CodeRabbit on #2071).
  const unavailable = adult ? refusal : ADULTS_ONLY;

  useEffect(() => { if (adult) read(); }, [adult, read]);
  useEffect(() => { if (notice) noticeRef.current?.focus(); }, [notice]);

  const unblock = async (row) => {
    if (sending.current) return;
    sending.current = true;
    setBusyId(row.id);
    setError(null);
    setNotice(null);
    try {
      await api.delete(`/contact-blocks/${encodeURIComponent(row.id)}`);
      // Removed: its row goes now, so a reread that fails never leaves it beside "is unblocked" (CodeRabbit on #2071).
      if (live.current) setList(prev => prev && { ...prev, blocks: prev.blocks.filter(b => b.id !== row.id) });
      await read();
      if (live.current) setNotice(`${row.name} is unblocked.`);
    } catch (err) {
      if (live.current) setError(wordsOf(err, "This block couldn't be removed. Try again."));
      await read();
    } finally {
      sending.current = false;
      if (live.current) setBusyId(null);
    }
  };

  let body;
  if (unavailable) {
    body = <p className="text-[15px] text-equine-ink">{unavailable}</p>;
  } else if (loadError && !list) {
    body = (
      <div className="space-y-3">
        <p role="alert" className="text-[15px] text-equine-ink">{loadError}</p>
        <button type="button" onClick={() => { setLoadError(null); read(); }} className="btn-secondary">Try again</button>
      </div>
    );
  } else if (!list) {
    body = <p role="status" className="text-[15px] text-equine-inkMuted">Loading your blocked list…</p>;
  } else {
    body = (
      <>
        <h2 className="font-display text-2xl text-equine-ivory">People you've blocked in {list.barn}</h2>
        {!list.complete && (
          <p className="mt-2 text-[15px] text-equine-ink">Only your {LISTED} most recent blocks are shown here.</p>
        )}
        {list.blocks.length === 0 ? (
          <p className="mt-3 text-[15px] text-equine-ink">
            {`You haven't blocked anyone in ${list.barn}. To block someone, open a message they sent you in Messages.`}
          </p>
        ) : (
          <ul aria-label={`People you've blocked in ${list.barn}`} className="mt-4 space-y-3">
            {list.blocks.map(row => (
              <li key={row.id} aria-label={row.name} className="rounded-xl border border-equine-hairline p-4">
                <div className="flex items-start justify-between gap-3 flex-wrap">
                  <div className="min-w-0">
                    <p className="text-[15px] text-equine-ivory font-medium">{row.name}</p>
                    <p className="text-sm text-equine-inkMuted">{`Blocked on ${fmtDate(row.blocked_at)}`}</p>
                  </div>
                  <StatusPill tone={row.in_effect ? "success" : "warning"}>
                    {row.in_effect ? "In effect" : "Not in effect now"}
                  </StatusPill>
                </div>
                <p className="mt-2 text-sm text-equine-ink">
                  {row.in_effect ? "Their messages and replies to you are refused."
                    : "They now manage this barn, or train you or your horse, so their messages still reach you. "
                      + "The block applies again if that ends."}
                </p>
                <button type="button" onClick={() => unblock(row)} aria-disabled={busyId === row.id || undefined}
                  aria-label={`Unblock ${row.name}`}
                  className="btn-secondary text-sm py-2 px-4 min-h-11 mt-3 aria-disabled:opacity-50">
                  {busyId === row.id ? "Unblocking…" : "Unblock"}
                </button>
              </li>
            ))}
          </ul>
        )}
        {notice && <p ref={noticeRef} tabIndex={-1} className="mt-4 text-[15px] text-equine-ink">{notice}</p>}
        {error && <p role="alert" className="mt-4 text-[15px] text-equine-ink">{error}</p>}
        {loadError && (
          <div className="mt-4 space-y-3">
            <p role="alert" className="text-[15px] text-equine-ink">{loadError}</p>
            <button type="button" onClick={() => { setLoadError(null); read(); }} className="btn-secondary">Try again</button>
          </div>
        )}
      </>
    );
  }

  return (
    <div data-testid="blocked-people-page">
      <PageHeader eyebrow="Settings" title="Blocked people"
        subtitle="People you've blocked can't start a conversation or reply to you in this barn." />
      <Link to="/settings" className="underline text-[15px]">Back to Settings</Link>
      <Card className="mt-4">{body}</Card>
    </div>
  );
}
