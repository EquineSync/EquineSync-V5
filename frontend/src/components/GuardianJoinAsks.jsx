import React, { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

// Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins, which /auth/me reports as guardian_first_joins): a rider
// under 18 who already has a login, and accepts an invitation to another barn, joins only once a parent or guardian
// agrees. One row per waiting request: agreeing makes the join, declining closes the invitation (the barn sees only
// that it was declined). The first answer from any of the child's guardians settles it. The list comes from
// GET /invites/guardian-asks; an answer is POST /invites/guardian-asks/{id}/agree or /decline, which answers with the
// list as it now stands (routes/invites.py, core/guardian_first_joins.py).
const HIDE_KEY = "guardian-join-asks-hidden";
export const ASK_INTRO = "As their parent or guardian, you decide. The first answer from any of their parents or "
  + "guardians settles each request.";
// True whether or not the answer was recorded: the list read after it can fail too.
export const ASK_FALLBACK = "We couldn't confirm your answer. Reload the page to see whether it was recorded.";
const ROLE_WORDS = { rider: "a rider", horse_owner: "a horse owner", parent: "a parent", trainer: "a trainer" };

function hiddenThisSession() {
  try { return sessionStorage.getItem(HIDE_KEY) === "1"; } catch { return false; }
}

export const answeredWords = (data) => (data?.answer === "agreed"
  ? `${data.child_name} has joined ${data.barn_name}.`
  : `${data?.child_name} won't join ${data?.barn_name} from this invitation.`);

// A 404, 409 or 410 (no longer on this guardian's list, answered meanwhile, or its invitation closed) is told above the
// list, which is read again; any other failure stays on the row.
export function AskRow({ item, onAnswered, onRefused }) {
  const [busy, setBusy] = useState(null);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState(null);
  const role = ROLE_WORDS[item.role];
  const send = async (answer) => {
    setBusy(answer);
    setError(null);
    try {
      const { data } = await api.post(`/invites/guardian-asks/${encodeURIComponent(item.id)}/${answer}`);
      onAnswered(data);
    } catch (e) {
      const detail = e?.response?.data?.detail;
      const words = (typeof detail === "string" && detail) || (typeof detail?.message === "string" && detail.message)
        || ASK_FALLBACK;
      const status = e?.response?.status;
      if (status === 404 || status === 409 || status === 410) onRefused(words);
      else setError(words);
    } finally {
      setBusy(null);
      setConfirming(false);
    }
  };
  return (
    <div className="rounded-xl border border-equine-inkMuted/30 p-3" data-testid={`guardian-ask-${item.id}`}>
      <div className="font-medium text-equine-ink" data-testid={`guardian-ask-what-${item.id}`}>
        {item.child_name} wants to join {item.barn_name}{role ? ` as ${role}` : ""}.
      </div>
      <div className="text-sm text-equine-inkMuted mt-0.5">
        They join only if you agree. If you decline, they won't join from this invitation, and {item.barn_name} sees
        only that it was declined.
      </div>
      {error && <div className="mt-2 text-[14px] text-equine-clay font-medium" role="alert">{error}</div>}
      {confirming ? (
        <div className="mt-3" data-testid={`guardian-ask-confirm-${item.id}`}>
          <div className="text-[14px] text-equine-ink">Decline this request? {item.child_name} won't join {item.barn_name} from this invitation.</div>
          <div className="flex flex-wrap gap-2 mt-2">
            <button type="button" className="btn-primary min-h-[44px] disabled:opacity-60" disabled={Boolean(busy)}
              onClick={() => send("decline")} data-testid={`guardian-ask-decline-yes-${item.id}`}>
              {busy === "decline" ? "Saving…" : "Yes, Decline"}
            </button>
            <button type="button" className="btn-secondary min-h-[44px]" disabled={Boolean(busy)}
              onClick={() => setConfirming(false)}>Cancel</button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2 mt-3">
          <button type="button" className="btn-primary min-h-[44px] disabled:opacity-60" disabled={Boolean(busy)}
            onClick={() => send("agree")} data-testid={`guardian-ask-agree-${item.id}`}>
            {busy === "agree" ? "Saving…" : "Agree"}
          </button>
          <button type="button" className="btn-secondary min-h-[44px]" disabled={Boolean(busy)}
            onClick={() => setConfirming(true)} data-testid={`guardian-ask-decline-${item.id}`}>Decline</button>
        </div>
      )}
    </div>
  );
}

export default function GuardianJoinAsks() {
  const { user } = useAuth();
  const [items, setItems] = useState([]);
  const [hidden, setHidden] = useState(hiddenThisSession);
  const [notice, setNotice] = useState(null);   // an answer's result, or a refusal's words, kept above the list
  const on = Boolean(user?.guardian_first_joins);
  // A read that fails keeps what is on screen; before the first read that is nothing.
  const load = useCallback(() => api.get("/invites/guardian-asks")
    .then((r) => setItems(r.data?.items || [])).catch(() => {}), []);
  useEffect(() => { if (user?.id && on) load(); }, [user?.id, on, load]);
  if (!on || hidden || (!items.length && !notice)) return null;
  const hide = () => {
    try { sessionStorage.setItem(HIDE_KEY, "1"); } catch { /* the requests return next visit */ }
    setHidden(true);
  };
  return (
    <div className="mx-5 lg:mx-10 mt-4 mb-2">
      <div className="equine-card p-4 text-sm" data-testid="guardian-join-asks">
        <div className="flex flex-wrap items-start gap-3">
          <div className="flex-1 min-w-[220px]">
            <div className="font-medium text-equine-ink mb-0.5">Join Requests</div>
            {items.length > 0 && <div className="text-equine-ink text-sm">{ASK_INTRO}</div>}
            {notice && (
              <div className="mt-1 text-[14px] text-equine-ink font-medium" role="status" data-testid="guardian-join-asks-notice">
                {notice}
              </div>
            )}
          </div>
          {items.length > 0
            ? <button type="button" className="btn-secondary min-h-[44px]" onClick={hide} data-testid="guardian-join-asks-later">Later</button>
            : <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setNotice(null)} data-testid="guardian-join-asks-dismiss">Dismiss</button>}
        </div>
        {items.length > 0 && (
          <div className="mt-3 space-y-3 max-h-96 overflow-y-auto" data-testid="guardian-join-asks-list">
            {items.map((item) => (
              <AskRow key={item.id} item={item}
                onAnswered={(data) => { setNotice(answeredWords(data)); setItems(data?.items || []); }}
                onRefused={(words) => { setNotice(words); load(); }} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
