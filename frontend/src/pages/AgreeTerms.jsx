// #1587 PR 5a (IDENTITY_FEATURES=terms_prompt): where a signed-in person agrees to the current Terms of Service and
// Privacy Policy. /auth/me says where they stand (terms_status). The page sends the versions it shows beside the boxes,
// as sign-up does, and the server checks them and records the agreement apart from sign-up's receipt. PR 5b's TermsGate
// shows it in a page's place while the person is held (`held`).
// A refusal of the versions is handled as on sign-up: a page older than the server is shut and says to reload (on the
// web) or to update the app; a page newer than the server says to try again later and keeps the boxes.
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { AccountCard, AccountShell } from "../components/AccountShell";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { NATIVE_BILLING_NOTE, isNativeShell, storeManagedNote } from "../lib/nativeShell";
import { BUTTON_PRIMARY } from "../lib/siteButtons";
import {
  LEGAL_VERSIONS_AHEAD_IN_APP, LEGAL_VERSIONS_AHEAD_ON_WEB, LEGAL_VERSIONS_CHANGED_ON_WEB, pageAhead, serverVersionsOf,
} from "./Signup";

export const AGREE_INTRO_NONE = "Please read and agree to our Terms of Service and Privacy Policy.";
export const AGREE_INTRO_OLDER =
  "We've updated our Terms of Service or Privacy Policy since you agreed. Please read and agree to the current versions.";
export const AGREE_DONE = "You've agreed to the current Terms of Service and Privacy Policy.";
export const AGREE_NOT_ASKED =
  "A parent or guardian agrees to the Terms of Service and Privacy Policy for a child's account.";
export const AGREE_NOTHING = "There's nothing to agree to here.";
// #1587 PR 5b: beside the agreement when it holds the person (components/TermsGate.jsx). /settings/your-data offers
// all three and is open to a held person, as its routes are.
export const AGREE_HELD_YOUR_DATA = "You can still download your data, sign out everywhere or delete your account.";
// The app can't save files (Your data says so), so in the app the download is on the web.
export const AGREE_HELD_YOUR_DATA_IN_APP =
  "You can still sign out everywhere or delete your account. To download your data, sign in on the web.";
export const AGREE_HELD_SIGN_OUT_FAILED = "Could not sign out. Please try again.";
// The lead (#1587, 17 Dec): a person who won't agree can still stop a paid plan. A control opens the same customer
// portal as the billing page; the plans come from the deletion check, which the hold allows. The portal opens a plan
// of the person's own with scope "own", and otherwise the barn they are standing in, for its management only; so a
// barn plan gets its control only when the check says it opens here, and a plan that can't be opened says where to go.
export const AGREE_HELD_PLAN = "Manage or cancel your plan";
export const AGREE_HELD_BARN_PLAN = "Manage or cancel your barn's plan";
export const HELD_PLAN_UNAVAILABLE =
  "Your plan can't be cancelled in the app right now. Email support@equine-sync.com to cancel it.";
export const HELD_BARN_PLAN_ELSEWHERE =
  "You pay for a barn's EquineSync plan that can't be opened from here. Email support@equine-sync.com to move the barn's billing or end its plan.";
// A refusal without words of its own for this person (no customer, no plan of their own, a Stripe failure): it never
// tells someone held to subscribe, since buying stays held.
export const PORTAL_FALLBACK = "Could not open the Stripe portal. Email support@equine-sync.com to cancel your plan.";
// The lead (#1587, 15 Dec): an older app bundle can't load the current text, so the person updates the app or agrees on
// the web; the words name both.
export const AGREE_CHANGED_IN_APP =
  "We couldn't confirm this app shows the current Terms of Service and Privacy Policy. Update the app, or sign in on the web, to read them and agree.";

const PATH = "/agree";

export default function AgreeTerms({ held = false, onAgreed }) {
  const { user, refreshMe, logout } = useAuth();
  const nativeShell = isNativeShell();
  const [terms, setTerms] = useState(false);
  const [privacy, setPrivacy] = useState(false);
  const [sending, setSending] = useState(false);
  const [agreed, setAgreed] = useState(false);
  // The server refused the versions this loaded page shows: it doesn't ask again.
  const [shut, setShut] = useState(false);
  const [error, setError] = useState(null);           // { words, next }
  const [signOutFailed, setSignOutFailed] = useState(false);
  const [plans, setPlans] = useState(null);           // what the deletion check names, for a held person
  const [planBusy, setPlanBusy] = useState(false);
  const [planError, setPlanError] = useState(null);

  useEffect(() => {
    if (!held) return undefined;
    let alive = true;
    Promise.resolve().then(() => api.get("/account/deletion-check"))
      .then((response) => { if (alive) setPlans(response?.data || null); })
      .catch(() => { if (alive) setPlans(null); });   // nothing to offer; the agreement still works
    return () => { alive = false; };
  }, [held]);
  const facilityPlans = plans?.facility_plans || [];
  const ownPlan = (plans?.plans_to_cancel || []).length > 0;
  const barnHere = facilityPlans.some((p) => p?.portal_opens_here === true);
  const barnElsewhere = facilityPlans.some((p) => p?.portal_opens_here !== true);   // or an older server, which doesn't say
  const cardPlan = ownPlan || barnHere;
  const portalOpens = plans?.portal_available !== false;
  const stores = [...new Set((plans?.store_subscriptions || []).map((s) => s?.manage_through).filter(Boolean))];
  const planNotes = [
    cardPlan && !portalOpens ? HELD_PLAN_UNAVAILABLE : null,
    cardPlan && portalOpens && nativeShell ? NATIVE_BILLING_NOTE : null,
    barnElsewhere ? HELD_BARN_PLAN_ELSEWHERE : null,
    stores.length > 0 ? storeManagedNote(stores.join(" and ")) : null,
  ].filter(Boolean);
  const offerPortal = cardPlan && portalOpens && !nativeShell;

  const openPortal = async (own) => {
    setPlanError(null);
    setPlanBusy(true);
    try {
      const { data } = await api.post("/subscriptions/customer-portal", {
        origin_url: window.location.origin, ...(own ? { scope: "own" } : {}),
      });
      window.location.assign(data.url);
    } catch (e) {
      // A refusal with a code carries words written for the person (a store plan, a plan needing review, a shared
      // customer); a plain one does not, so they get the fallback, which says where to go.
      const detail = e?.response?.data?.detail;
      setPlanError((typeof detail?.message === "string" && detail.message) || PORTAL_FALLBACK);
      setPlanBusy(false);
    }
  };
  const state = agreed ? "current" : user?.terms_status?.state;

  const send = async () => {
    setError(null);
    setSending(true);
    try {
      await api.post("/auth/terms/accept", {
        accept_terms: terms, accept_privacy: privacy, terms_version: TERMS_VERSION, privacy_version: PRIVACY_VERSION,
      });
      setAgreed(true);
      if (onAgreed) onAgreed();                        // #1587 PR 5b: the gate lifts now; the server has recorded it
      await refreshMe();                               // the reminder goes with the account read again
    } catch (e) {
      const detail = e?.response?.data?.detail;
      if (detail?.code === "legal_versions_changed" && pageAhead(serverVersionsOf(detail))) {
        setError({ words: nativeShell ? LEGAL_VERSIONS_AHEAD_IN_APP : LEGAL_VERSIONS_AHEAD_ON_WEB });
      } else if (detail?.code === "legal_versions_changed") {
        setTerms(false);
        setPrivacy(false);
        setShut(true);
        // On the web a reload fetches the current page and its versions; the app bundles them, so only an update helps.
        setError(nativeShell ? { words: AGREE_CHANGED_IN_APP } : { words: LEGAL_VERSIONS_CHANGED_ON_WEB, next: PATH });
      } else {
        setError({ words: (typeof detail === "string" && detail) || (typeof detail?.message === "string" && detail.message)
          || "We couldn't record your agreement. Please try again." });
      }
    } finally {
      setSending(false);
    }
  };

  const asking = state === "none" || state === "older";
  let body;
  if (state === "current") body = <p className="text-[15px] text-equine-ink" data-testid="agree-done">{AGREE_DONE}</p>;
  else if (state === "not_asked") body = <p className="text-[15px] text-equine-ink" data-testid="agree-not-asked">{AGREE_NOT_ASKED}</p>;
  else if (!asking) body = <p className="text-[15px] text-equine-ink" data-testid="agree-nothing">{AGREE_NOTHING}</p>;
  else {
    body = (
      <div data-testid="agree-form">
        <p className="text-[15px] text-equine-ink" data-testid="agree-intro">
          {state === "older" ? AGREE_INTRO_OLDER : AGREE_INTRO_NONE}
        </p>
        <div className="mt-6 space-y-3">
          <label className="flex items-start gap-3 text-[14px] text-equine-ink cursor-pointer">
            <input type="checkbox" checked={terms} disabled={shut} onChange={(e) => setTerms(e.target.checked)}
              className="mt-0.5" data-testid="agree-terms" />
            <span>
              I agree to the EquineSync{" "}
              <Link to="/terms" target="_blank" rel="noopener noreferrer" className="text-equine-ink underline" data-testid="agree-terms-link">
                Terms of Service
              </Link>
              {" "}(version {TERMS_VERSION}).
            </span>
          </label>
          <label className="flex items-start gap-3 text-[14px] text-equine-ink cursor-pointer">
            <input type="checkbox" checked={privacy} disabled={shut} onChange={(e) => setPrivacy(e.target.checked)}
              className="mt-0.5" data-testid="agree-privacy" />
            <span>
              I agree to the EquineSync{" "}
              <Link to="/privacy" target="_blank" rel="noopener noreferrer" className="text-equine-ink underline" data-testid="agree-privacy-link">
                Privacy Policy
              </Link>
              {" "}(version {PRIVACY_VERSION}).
            </span>
          </label>
        </div>
        {error && (
          <div className="mt-5 text-[14px]" role="alert" data-testid="agree-error">
            <div className="text-equine-clay font-medium">{error.words}</div>
            {error.next && (
              // A plain link, so the browser fetches the page again.
              <a href={error.next} className="mt-2 inline-block text-equine-ink underline" data-testid="agree-error-next">Reload this page</a>
            )}
          </div>
        )}
        <button type="button" onClick={send} disabled={shut || sending || !(terms && privacy)}
          className={`${BUTTON_PRIMARY} disabled:opacity-40 disabled:cursor-not-allowed mt-8 px-6 py-3 text-[15px]`}
          data-testid="agree-submit">
          {sending ? "Saving…" : "Agree"}
        </button>
      </div>
    );
  }

  return (
    <AccountShell testId="agree-page">
      <main className="flex-1 w-full max-w-xl mx-auto px-6 pb-16">
        <AccountCard className="p-6 sm:p-8">
          <h1 className="font-display text-3xl font-medium text-equine-ink mb-4">Terms of Service and Privacy Policy</h1>
          {body}
          {!asking && (
            <Link to="/dashboard" className={`${BUTTON_PRIMARY} mt-8 px-6 py-3 text-[15px]`} data-testid="agree-continue">
              Continue
            </Link>
          )}
          {held && (
            <div className="mt-8 border-t border-equine-hairline pt-5 text-[14px] text-equine-ink">
              <p data-testid="agree-held-your-data">
                {nativeShell ? AGREE_HELD_YOUR_DATA_IN_APP : AGREE_HELD_YOUR_DATA}{" "}
                <Link to="/settings/your-data" className="underline" data-testid="agree-your-data-link">Your data</Link>
              </p>
              <button type="button" className="mt-3 underline" data-testid="agree-sign-out"
                onClick={() => {
                  setSignOutFailed(false);
                  try { Promise.resolve(logout()).catch(() => setSignOutFailed(true)); } catch { setSignOutFailed(true); }
                }}>
                Sign Out
              </button>
              {signOutFailed && (
                <p role="alert" className="mt-2 text-equine-clay" data-testid="agree-sign-out-error">{AGREE_HELD_SIGN_OUT_FAILED}</p>
              )}
              {offerPortal && ownPlan && (
                <button type="button" onClick={() => openPortal(true)} disabled={planBusy}
                  className="mt-3 block underline disabled:opacity-60" data-testid="agree-held-plan">
                  {AGREE_HELD_PLAN}
                </button>
              )}
              {offerPortal && barnHere && (
                <button type="button" onClick={() => openPortal(false)} disabled={planBusy}
                  className="mt-3 block underline disabled:opacity-60" data-testid="agree-held-barn-plan">
                  {AGREE_HELD_BARN_PLAN}
                </button>
              )}
              {planNotes.length > 0 && (
                <p className="mt-3 text-equine-inkMuted" data-testid="agree-held-plan-note">{planNotes.join(" ")}</p>
              )}
              {planError && (
                <p role="alert" className="mt-2 text-equine-clay" data-testid="agree-held-plan-error">{planError}</p>
              )}
            </div>
          )}
        </AccountCard>
      </main>
    </AccountShell>
  );
}
