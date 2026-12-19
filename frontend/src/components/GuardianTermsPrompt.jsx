import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";

// #1587 PR 4 (IDENTITY_FEATURES=guardian_terms, which /auth/me reports as guardian_terms): a guardian who counts for a
// child (the rule that lets staff issue the child's login, and not a known minor) agrees to the Terms of Service and
// Privacy Policy for each child with their own login, in every barn. One row per child, each with its own boxes. It is
// a reminder: nothing about the child's login changes, and nobody is held. The list comes from GET /me/guardian-terms; an agreement is
// POST /me/guardian-terms/{student_profile_id}, which checks the versions shown and both yeses, as the guardian's own
// agreement does (routes/guardian_terms.py).
const HIDE_KEY = "guardian-terms-prompt-hidden";
export const GUARDIAN_TERMS_INTRO = "As their parent or guardian, you agree for each child under 18 who has their own "
  + "login. One parent or guardian's agreement covers a child. Nothing about their login changes while you decide.";
// True whether or not the agreement was written: the list read after a recorded agreement can fail too.
export const GUARDIAN_TERMS_FALLBACK = "We couldn't confirm your agreement. Reload the page to see whether it was recorded.";
const STATE_WORDS = { none: "Not agreed yet", older: "Agreed to an earlier version" };

function hiddenThisSession() {
  try { return sessionStorage.getItem(HIDE_KEY) === "1"; } catch { return false; }
}

// A 404 (the child is no longer on this guardian's list) or 409 (the versions shown aren't current) is told by the
// reminder itself, above the list, so the words stay when the list is read again and the child's row goes. Any other
// failure stays on the row, which keeps its boxes.
export function ChildRow({ item, onListing, onRefused }) {
  const [terms, setTerms] = useState(false);
  const [privacy, setPrivacy] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const id = `guardian-terms-${item.student_profile_id}`;
  const agree = async () => {
    setBusy(true);
    setError(null);
    try {
      const { data } = await api.post(`/me/guardian-terms/${encodeURIComponent(item.student_profile_id)}`, {
        accept_terms: terms, accept_privacy: privacy, terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION,
      });
      onListing(data);
    } catch (e) {
      const detail = e?.response?.data?.detail;
      const words = (typeof detail?.message === "string" && detail.message) || (typeof detail === "string" && detail)
        || GUARDIAN_TERMS_FALLBACK;
      const status = e?.response?.status;
      if (status === 404 || status === 409) onRefused(words);   // the list or the versions changed
      else setError(words);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="rounded-xl border border-equine-graphite/50 p-3" data-testid={`guardian-terms-row-${item.student_profile_id}`}>
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <span className="font-medium text-equine-ink">{item.name}</span>
        <span className="pill bg-equine-soft text-equine-ink border-equine-graphite/50" data-testid={`guardian-terms-state-${item.student_profile_id}`}>
          {STATE_WORDS[item.state] || STATE_WORDS.none}
        </span>
      </div>
      <div className="space-y-2">
        <label className="flex items-start gap-3 text-[14px] text-equine-ink cursor-pointer" htmlFor={`${id}-terms`}>
          <input id={`${id}-terms`} type="checkbox" checked={terms} onChange={(e) => setTerms(e.target.checked)} className="mt-0.5" />
          <span>
            I agree to the EquineSync{" "}
            <Link to="/terms" target="_blank" rel="noopener noreferrer" className="text-equine-ink underline">Terms of Service</Link>
            {" "}(version {TERMS_VERSION}) for {item.name}.
          </span>
        </label>
        <label className="flex items-start gap-3 text-[14px] text-equine-ink cursor-pointer" htmlFor={`${id}-privacy`}>
          <input id={`${id}-privacy`} type="checkbox" checked={privacy} onChange={(e) => setPrivacy(e.target.checked)} className="mt-0.5" />
          <span>
            I agree to the EquineSync{" "}
            <Link to="/privacy" target="_blank" rel="noopener noreferrer" className="text-equine-ink underline">Privacy Policy</Link>
            {" "}(version {PRIVACY_VERSION}) for {item.name}.
          </span>
        </label>
      </div>
      {error && <div className="mt-2 text-[14px] text-equine-clay font-medium" role="alert">{error}</div>}
      <button type="button" onClick={agree} disabled={busy || !(terms && privacy)}
        className="btn-primary min-h-[44px] mt-3 disabled:opacity-60">
        {busy ? "Saving…" : `Agree for ${item.name}`}
      </button>
    </div>
  );
}

export default function GuardianTermsPrompt() {
  const { user } = useAuth();
  const [items, setItems] = useState([]);
  const [open, setOpen] = useState(false);
  const [hidden, setHidden] = useState(hiddenThisSession);
  const [notice, setNotice] = useState(null);             // a refusal's words, kept above the list
  const on = Boolean(user?.guardian_terms);
  // A read that fails keeps what is on screen; before the first read that is nothing.
  const load = useCallback(() => api.get("/me/guardian-terms")
    .then((r) => setItems(r.data?.items || [])).catch(() => {}), []);
  useEffect(() => { if (user?.id && on) load(); }, [user?.id, on, load]);
  if (!on || hidden || (!items.length && !notice)) return null;

  const title = items.length === 1
    ? `Agree to the Terms of Service and Privacy Policy for ${items[0].name}'s account`
    : "Agree to the Terms of Service and Privacy Policy for your children's accounts";
  const hide = () => {
    try { sessionStorage.setItem(HIDE_KEY, "1"); } catch { /* the reminder returns next visit */ }
    setHidden(true);
  };

  return (
    <div className="mx-5 lg:mx-10 mt-4 mb-2">
      <div className="equine-card p-4 text-sm" data-testid="guardian-terms-prompt">
        <div className="flex flex-wrap items-start gap-3">
          <div className="flex-1 min-w-[220px]">
            {items.length > 0 && <div className="font-medium text-equine-ink mb-0.5">{title}</div>}
            {items.length > 0 && <div className="text-equine-ink text-sm">{GUARDIAN_TERMS_INTRO}</div>}
            {notice && (
              <div className="mt-1 text-[14px] text-equine-clay font-medium" role="alert" data-testid="guardian-terms-notice">
                {notice}
              </div>
            )}
          </div>
          {items.length > 0 && (
            <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setOpen((o) => !o)} aria-expanded={open}
              data-testid="guardian-terms-toggle">
              {open ? "Hide list" : "Read and agree"}
            </button>
          )}
          <button type="button" className="btn-secondary min-h-[44px]" onClick={hide} data-testid="guardian-terms-later">Later</button>
        </div>
        {open && items.length > 0 && (
          <div className="mt-3 space-y-3 max-h-96 overflow-y-auto" data-testid="guardian-terms-list">
            {items.map((item) => (
              <ChildRow key={item.student_profile_id} item={item}
                onListing={(data) => { setNotice(null); setItems(data?.items || []); }}
                onRefused={(words) => { setNotice(words); load(); }} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
