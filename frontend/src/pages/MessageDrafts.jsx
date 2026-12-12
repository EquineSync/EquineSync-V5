// FF-28-R001 PR 1 (COMMS_FEATURES=messages_navigation): Messages' Drafts view. It lists the reader's message drafts for
// this barn from their private drafts (GET /recovery-drafts/catalogue): a new message (`message_composer`, which the
// composer on /messaging restores) and a reply in a conversation (`participant_reply`, which its conversation restores).
// Other kinds of private draft stay on the all-drafts page. With the switch off, this address goes to /messaging.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, Navigate } from "react-router-dom";
import { api, fmtDateTime } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { Card, PageHeader } from "../components/Primitives";
import SignInAgain from "../components/SignInAgain";
import { conversationHref } from "../lib/participantInbox";
import { useMessageViews } from "../lib/messageViews";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

const KINDS = {
  message_composer: { title: "New message", open: "Open new message", href: () => "/messaging" },
  participant_reply: { title: "Reply in a conversation", open: "Open reply", href: (row) => conversationHref(row.subject_id) },
};
// The catalogue gives 50 drafts a page, of every kind; reading stops here rather than for ever, and says so.
const MAX_PAGES = 20;

export default function MessageDrafts() {
  const { user } = useAuth();
  const { barnId, capture, locked, requestConfig } = useOperationalContext(() => {});
  const { phase, views, retry } = useMessageViews(user, barnId);
  if (locked) {
    return <p role="status" className="text-[13px] text-equine-ink">Your account changed. Open Messages again to see its drafts.</p>;
  }
  if (phase === "asking") return <p role="status" className="text-[13px] text-equine-inkMuted">Checking…</p>;
  if (phase === "failed") {
    return (
      <div role="alert" className="text-[13px] text-equine-ink">
        Messages couldn't be checked.
        <button type="button" className="ml-2 underline min-h-[44px] min-w-[44px] px-2" onClick={retry}>Retry</button>
      </div>
    );
  }
  if (!views.includes("drafts")) return <Navigate to="/messaging" replace />;
  return <DraftList capture={capture} requestConfig={requestConfig} />;
}

function DraftList({ capture, requestConfig }) {
  const [state, setState] = useState({ phase: "loading", rows: [] });
  const latest = useRef(0);
  const load = useCallback(async () => {
    const scoped = capture();
    const seq = ++latest.current;
    setState({ phase: "loading", rows: [] });
    try {
      const rows = [];
      let after = null;
      for (let page = 0; page < MAX_PAGES; page += 1) {
        const { data } = await api.get("/recovery-drafts/catalogue",
          { ...requestConfig, params: { state: "active", ...(after ? { after } : {}) } });
        if (seq !== latest.current) return;   // the page was left, or read again
        rows.push(...(data?.items || []).filter((row) => KINDS[row.adapter]));
        after = data?.next_after || null;
        if (!after) break;
      }
      if (seq === latest.current && scoped()) setState({ phase: after ? "tooMany" : "loaded", rows: after ? [] : rows });
    } catch (error) {
      if (seq !== latest.current || !scoped()) return;
      setState({ phase: error?.response?.status === 401 ? "signedOut" : "failed", rows: [] });
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); return () => { latest.current += 1; }; }, [load]);

  return (
    <div data-testid="message-drafts-page">
      <PageHeader eyebrow="Messages" title="Message drafts"
        subtitle="Messages and replies you started and haven't sent. Opening one doesn't send it." />
      <Card className="mt-4">
        {state.phase === "loading" && <p role="status" className="text-[13px] text-equine-inkMuted">Checking for message drafts…</p>}
        {state.phase === "signedOut" && <SignInAgain testid="message-drafts" />}
        {state.phase === "failed" && (
          <div role="alert" className="text-[13px] text-equine-ink">
            Your message drafts couldn't be loaded.
            <button type="button" className="ml-2 underline min-h-[44px] min-w-[44px] px-2" onClick={load}>Retry</button>
          </div>
        )}
        {state.phase === "tooMany" && (
          <p role="alert" className="text-[13px] text-equine-ink">You have more private drafts than this page can read.</p>
        )}
        {state.phase === "loaded" && !state.rows.length && <p className="text-[13px] text-equine-ink">You have no message drafts.</p>}
        {state.phase === "loaded" && state.rows.length > 0 && (
          <ul aria-label="Message drafts" className="space-y-3">
            {state.rows.map((row) => {
              const kind = KINDS[row.adapter];
              return (
                <li key={row.draft_id} className="border rounded-xl p-4">
                  <h2 className="font-semibold text-equine-ink">{kind.title}</h2>
                  <p className="text-[13px] text-equine-inkMuted">
                    Last saved {fmtDateTime(row.updated_at, "not yet")}
                  </p>
                  <Link to={kind.href(row)} className="inline-block mt-2 underline min-h-[44px]">{kind.open}</Link>
                </li>
              );
            })}
          </ul>
        )}
        <p className="mt-4 text-[13px]">
          <Link to="/account/private-drafts" className="underline">All your private drafts</Link>
        </p>
      </Card>
    </div>
  );
}
