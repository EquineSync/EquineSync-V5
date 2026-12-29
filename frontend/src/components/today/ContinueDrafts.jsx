import React, { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, activeBarn } from "../../lib/api";
import { useAuth } from "../../context/AuthContext";
import { privateDraftHome, privateDraftLabel, privateDraftLinkState } from "../../pages/PrivateDrafts";
import { registerRecoveryLifecycle } from "../../lib/recoveryLifecycle";

// FF-39-R001 (Q33, approved 27 Dec 2026): Today lists the reader's own open drafts, one line each, and each line
// links back to the form that reopens it. It reads what Private Drafts lists (GET /recovery-drafts/catalogue, state
// active), with the same names and links, so there is no second store. The server keeps only this person's drafts
// for this barn that they may still open, so a draft that was finished, discarded or is no longer permitted is not
// listed, after a restart as at any other time. Nothing is kept on the device between visits. A read that fails
// shows nothing here; Private Drafts, under Account, still lists them all.
export const SHORT_LIST = 5;

export default function ContinueDrafts() {
  const { user } = useAuth() || {};
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  return <DraftLines key={JSON.stringify([user?.id, barn, user?.role])} user={user} barn={barn} />;
}

const savedAt = (row) => Date.parse(row.updated_at || "") || 0;

function DraftLines({ user, barn }) {
  const [rows, setRows] = useState([]), [more, setMore] = useState(false);
  const generation = useRef(0);
  useEffect(() => {
    // Signing out or locking clears the list, as it clears Private Drafts.
    const remove = registerRecoveryLifecycle({ seal: async () => { generation.current += 1; setRows([]); setMore(false); return true; } });
    return () => { generation.current += 1; remove(); };
  }, []);
  useEffect(() => {
    if (!user?.id || !barn) return;
    const attempt = ++generation.current;
    api.get("/recovery-drafts/catalogue", { _expectedUser: user.id, _expectedBarn: barn, params: { state: "active" } })
      .then(({ data }) => {
        if (attempt !== generation.current) return;
        // A line only for a draft whose form can take it back: not a read-only copy, and only where Private Drafts
        // has an editor to open.
        const open = (data?.items || []).filter((row) => row.state === "active" && !row.read_only
          && privateDraftHome(row.adapter, row.subject_id, row.record_id, user.role));
        open.sort((a, b) => savedAt(b) - savedAt(a));
        setRows(open.slice(0, SHORT_LIST));
        setMore(open.length > SHORT_LIST || Boolean(data?.next_after));
      })
      .catch(() => { if (attempt === generation.current) { setRows([]); setMore(false); } });
  }, [user?.id, user?.role, barn]);
  if (!rows.length) return null;
  return (
    <section aria-labelledby="continue-drafts-heading" data-testid="continue-drafts"
      className="rounded-xl border border-equine-hairline bg-equine-card p-5 mb-6">
      <h2 id="continue-drafts-heading" className="text-base font-semibold">Continue Where You Left Off</h2>
      <ul className="mt-2 space-y-1">
        {rows.map((row) => (
          <li key={row.draft_id} className="flex flex-wrap items-center gap-x-3">
            <Link to={privateDraftHome(row.adapter, row.subject_id, row.record_id, user.role)}
              state={privateDraftLinkState(row, user.id, barn)} data-testid={`continue-draft-${row.draft_id}`}
              className="underline capitalize min-h-[44px] inline-flex items-center">
              {privateDraftLabel(row.adapter, row.subject_id)}
            </Link>
            {row.updated_at && <span className="text-sm text-equine-inkMuted">
              Last saved: {new Date(row.updated_at).toLocaleString()}</span>}
          </li>
        ))}
      </ul>
      {more && <Link to="/account/private-drafts" data-testid="continue-drafts-all"
        className="underline min-h-[44px] inline-flex items-center">Private Drafts</Link>}
    </section>
  );
}
