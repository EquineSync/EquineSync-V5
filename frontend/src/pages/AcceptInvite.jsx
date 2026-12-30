import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, tokens, fmtDate } from "../lib/api";
import { PRIVACY_VERSION, TERMS_VERSION } from "../lib/legalVersions";
import { isNativeShell } from "../lib/nativeShell";
import {
  LEGAL_VERSIONS_AHEAD_IN_APP, LEGAL_VERSIONS_AHEAD_ON_WEB, LEGAL_VERSIONS_CHANGED_IN_APP, LEGAL_VERSIONS_CHANGED_ON_WEB,
  pageAhead, pageBehind, serverVersionsOf,
} from "./Signup";
import { AccountPanel } from "../components/AccountShell";
import { Logo } from "../components/Logo";
import { BUTTON_OUTLINE, BUTTON_PRIMARY } from "../lib/siteButtons";
import { PasswordInput } from "../components/PasswordInput";
import { useAuth } from "../context/AuthContext";
import { SETUP_ROUTE } from "../lib/roleLanding";
import { toast } from "sonner";
import { ShieldCheck, AlertTriangle } from "lucide-react";

// Founder, 24 Dec 2026 (IDENTITY_FEATURES=guardian_first_joins): a rider under 18 with a login joins another barn only once
// a parent or guardian agrees. The server's own sentence when the accept waits (core/guardian_first_joins.py).
export const guardianWaitWords = (barnName) => `We've asked your parent or guardian to agree before you join `
  + `${barnName || "the barn"}. You'll join as soon as one of them agrees.`;

export default function AcceptInvite() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const token = params.get("token");
  const [invite, setInvite] = useState(null);
  const [error, setError] = useState("");
  // FF-04-R001: a link that was valid once (revoked, accepted, expired) tells the invitee how to go on.
  const [askAgain, setAskAgain] = useState(false);
  const [fullName, setFullName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [birthdate, setBirthdate] = useState("");
  // #1587 PR 3 (IDENTITY_FEATURES=account_terms): the agreement, when the invitation says the form asks for it.
  const [acceptTerms, setAcceptTerms] = useState(false);
  const [acceptPrivacy, setAcceptPrivacy] = useState(false);
  const [termsError, setTermsError] = useState(null);   // { words, next }
  const [termsShut, setTermsShut] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const { setSession, refreshMe } = useAuth();
  // FF-04-R001: each opening of a link on this page is numbered, and ends (before the next is painted) when the link
  // changes or the page is left, so an answer that comes back for an earlier opening (even of the same link) is that
  // opening's, and is ignored.
  const opening = useRef(0);
  const aheadRefusals = useRef(0);
  useLayoutEffect(() => {   // each link starts clean, before it is painted
    setInvite(null); setError(""); setAskAgain(false);
    setSubmitting(false); setPassword(""); setConfirm(""); setBirthdate("");
    setAcceptTerms(false); setAcceptPrivacy(false); setTermsError(null); setTermsShut(false);
    return () => { opening.current += 1; };
  }, [token]);

  useEffect(() => {
    // FF-04-R001: a late answer for a link no longer open here is ignored.
    let current = true;
    if (!token) { setError("Missing invitation token"); return undefined; }
    // FF-02-R009 (IDENTITY_FEATURES=account_terms): the link names the pair the accept checks. A page that shows an older
    // version says so before it sends, with the words a refusal brings; the boxes stay, and the server still checks.
    // The warning is `early` (a send keeps it) and replaces a page-ahead one (`ahead`, "try again later"): the server
    // has since moved past this page, so a reload (or an update) can help now.
    const behind = (data, refusalsAtRead) => {
      if (!current || refusalsAtRead !== aheadRefusals.current || !pageBehind(serverVersionsOf(data))) return;
      setTermsError((shown) => (shown && !shown.ahead ? shown
        : isNativeShell() ? { words: LEGAL_VERSIONS_CHANGED_IN_APP, early: true }
          : { words: LEGAL_VERSIONS_CHANGED_ON_WEB, next: `/accept-invite?token=${encodeURIComponent(token)}`, early: true }));
    };
    const firstRead = aheadRefusals.current;
    api.get(`/invites/verify?token=${encodeURIComponent(token)}`)
      .then((r) => { if (current) { setInvite(r.data); setFullName(r.data.full_name || ""); behind(r.data, firstRead); } })
      .catch((e) => {
        if (!current) return;
        setAskAgain(e?.response?.status === 410);
        setError(e?.response?.data?.detail || "This invitation link is no longer valid.");
      });
    // Read again when the tab comes back into view; only the versions are taken from it, so the form stays as it is.
    const back = () => {
      if (document.visibilityState !== "visible") return;
      const refusalsAtRead = aheadRefusals.current;
      api.get(`/invites/verify?token=${encodeURIComponent(token)}`)
        .then((r) => behind(r?.data, refusalsAtRead)).catch(() => {});
    };
    document.addEventListener("visibilitychange", back);
    return () => { current = false; document.removeEventListener("visibilitychange", back); };
  }, [token]);

  const isRider = invite?.role === "rider";
  // IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): every new account gives a date of birth.
  const asksBirthdate = isRider || invite?.birthdate_required === true;
  // #1587 PR 3: asked only when the invitation says so; otherwise the form is as it was and sends nothing new.
  const asksTerms = invite?.terms_required === true;
  const nativeShell = isNativeShell();

  const submit = async (e) => {
    e.preventDefault();
    if (password.length < 8) return toast.error("Password must be at least 8 characters");
    if (password !== confirm) return toast.error("Passwords don't match");
    setSubmitting(true);
    const submittedIn = opening.current;
    try {
      // FF-04-R008: a rider invitation records the rider's date of birth.
      const body = { token, password, full_name: fullName, ...(asksBirthdate && birthdate ? { birthdate } : {}),
        ...(asksTerms ? { accept_terms: acceptTerms, accept_privacy: acceptPrivacy, terms_version: TERMS_VERSION,
          privacy_version: PRIVACY_VERSION } : {}) };
      // A send clears the last answer's words, not the early warning: a send that fails for another reason (the
      // network, say) leaves it, and the server's own answer replaces it.
      setTermsError((shown) => (shown?.early ? shown : null));
      const r = await api.post("/invites/accept", body);
      if (opening.current !== submittedIn) return;   // FF-04-R001: accepted for an earlier opening; this page moved on
      tokens.set({ token: r.data.token, refresh_token: r.data.refresh_token });
      if (setSession) setSession(r.data.user);
      toast.success("Welcome to the barn");
      if (r.data.auto_launch_onboarding) {
        navigate(SETUP_ROUTE, { replace: true });
      } else {
        navigate("/", { replace: true });
      }
      // The answer above is the plain account. /auth/me adds what the app asks for first, the color choice included.
      refreshMe?.();
    } catch (e) {
      // FF-04-R001: a link was opened here since this was sent: the answer was that earlier opening's.
      if (opening.current !== submittedIn) return;
      // Revoked (or claimed by another attempt) while the form was open: the form gives way to the answer.
      if (e?.response?.data?.detail?.code === "invitation_no_longer_valid") { setError(e.response.data.detail.message); return; }

      const detail = e?.response?.data?.detail;
      // #1587 PR 3: the versions shown, refused as on sign-up. A page newer than the server keeps the boxes and says
      // to try later; an older one is shut, and on the web a reload fetches the current page and its versions (the
      // app bundles them, so only an update helps).
      if (detail?.code === "legal_versions_changed" && pageAhead(serverVersionsOf(detail))) {
        // A verification already in flight predates this refusal, even if it arrives later.
        aheadRefusals.current += 1;
        setTermsError({ words: nativeShell ? LEGAL_VERSIONS_AHEAD_IN_APP : LEGAL_VERSIONS_AHEAD_ON_WEB, ahead: true });
        return;
      }
      if (detail?.code === "legal_versions_changed") {
        setAcceptTerms(false); setAcceptPrivacy(false); setTermsShut(true);
        setTermsError(nativeShell ? { words: LEGAL_VERSIONS_CHANGED_IN_APP }
          : { words: LEGAL_VERSIONS_CHANGED_ON_WEB, next: `/accept-invite?token=${encodeURIComponent(token || "")}` });
        return;
      }
      // A minor's accept waiting for a parent or guardian answers 409 with a sentence, which an older page shows as
      // it is. This page reads the link again, and a link that is waiting shows the wait instead of the form.
      if (e?.response?.status === 409 && typeof detail === "string") {
        try {
          const again = await api.get(`/invites/verify?token=${encodeURIComponent(token)}`);
          if (opening.current !== submittedIn) return;
          if (again.data?.awaiting_guardian === true) { setInvite(again.data); return; }
        } catch { /* the sentence below says what happened */ }
        if (opening.current !== submittedIn) return;
      }
      toast.error(detail?.message || (typeof detail === "string" ? detail : "") || "Could not accept invitation");
    } finally { if (opening.current === submittedIn) setSubmitting(false); }
  };

  return (
    <div className="es-light min-h-screen w-full grid lg:grid-cols-2 bg-equine-black" data-testid="accept-invite-page">
      <AccountPanel eyebrow="You've Been Invited" title="A seat at the barn awaits.">
        Set your password to join the team. A short guided setup follows so you can get started.
      </AccountPanel>

      <div className="flex items-center justify-center px-6 py-12">
        <div className="w-full max-w-md">
          <div className="lg:hidden mb-10 [&_.es-tagline]:whitespace-nowrap"><Logo /></div>
          {error && (
            <div className="equine-card p-8 text-center" data-testid="invite-error">
              <AlertTriangle className="mx-auto text-equine-clay mb-3" />
              <h2 className="font-display text-2xl text-equine-ink mb-2">Invitation Unavailable</h2>
              <p className="text-equine-inkMuted text-[15px]">{error}</p>
              {askAgain && (
                <p className="mt-3 text-equine-inkMuted text-[15px]" data-testid="invite-ask-again">
                  If you've already joined, sign in. If not, ask the person who invited you to send a new invitation.
                </p>
              )}
              <button onClick={() => navigate("/login")} className={`${BUTTON_OUTLINE} mt-5 min-h-[44px] px-5 text-[15px]`}>Go to Sign In</button>
            </div>
          )}

          {!error && !invite && <div className="text-equine-inkMuted">Verifying your invitation…</div>}

          {!error && invite?.awaiting_guardian === true && (
            <div className="equine-card p-8 text-center" data-testid="invite-awaiting-guardian">
              <ShieldCheck className="mx-auto text-equine-ink mb-3" />
              <h2 className="font-display text-2xl text-equine-ink mb-2">Awaiting Guardian</h2>
              <p className="text-equine-inkMuted text-[15px]">{guardianWaitWords(invite.barn?.name)}</p>
              <button onClick={() => navigate("/login")} className={`${BUTTON_OUTLINE} mt-5 min-h-[44px] px-5 text-[15px]`}>Sign In</button>
            </div>
          )}

          {!error && invite && invite.awaiting_guardian !== true && (
            <>
              <div className="label-eyebrow mb-4">Welcome to {invite.barn?.name || <span className="normal-case">EquineSync</span>}</div>
              <h1 className="font-display text-4xl text-equine-ink leading-none">Set Your Password</h1>
              <p className="mt-3 text-equine-inkMuted">
                You've been invited as <span className="text-equine-ink capitalize">{invite.role.replace('_', ' ')}</span> by <span className="text-equine-ink">{invite.invited_by_name}</span>.
              </p>

              <form onSubmit={submit} className="mt-8 space-y-5" data-testid="accept-form">
                <div>
                  <label className="label-eyebrow block mb-2">Email</label>
                  <div className="text-[15px] text-equine-inkMuted bg-equine-soft border border-equine-graphite/60 rounded-xl px-4 py-3">{invite.email}</div>
                </div>
                <div>
                  <label className="label-eyebrow block mb-2">Full name</label>
                  <input value={fullName} onChange={(e) => setFullName(e.target.value)} required data-testid="accept-name"
                    className="input-field" />
                </div>
                {asksBirthdate && (
                  <div>
                    <label className="label-eyebrow block mb-2">Date of birth</label>
                    <input type="date" value={birthdate} onChange={(e) => setBirthdate(e.target.value)} required data-testid="accept-birthdate"
                      className="input-field" />
                    <div className="mt-1 text-[15px] text-equine-inkMuted" data-testid="accept-birthdate-hint">
                      {invite?.birthdate_required ? "Every account gives a date of birth. Anyone under 18 joins through a parent or guardian." : "Riders under 18 join through a parent or guardian."}
                    </div>
                  </div>
                )}
                <div>
                  <label htmlFor="accept-password" className="label-eyebrow block mb-2">New password</label>
                  <PasswordInput key={token} id="accept-password" name="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={8} data-testid="accept-password"
                    className="input-field" />
                </div>
                <div>
                  <label htmlFor="accept-confirm" className="label-eyebrow block mb-2">Confirm password</label>
                  <PasswordInput key={token} id="accept-confirm" name="confirmed password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required minLength={8} data-testid="accept-confirm"
                    className="input-field" />
                </div>
                {asksTerms && (
                  <div className="space-y-3" data-testid="accept-agreement">
                    <label className="flex items-start gap-3 text-[14px] text-equine-ink cursor-pointer">
                      <input type="checkbox" checked={acceptTerms} disabled={termsShut}
                        onChange={(e) => setAcceptTerms(e.target.checked)} className="mt-0.5" data-testid="accept-terms" />
                      <span data-testid="accept-terms-label">
                        I agree to the EquineSync{" "}
                        <Link to="/terms" target="_blank" rel="noopener noreferrer" className="text-equine-ink underline" data-testid="accept-terms-link">
                          Terms of Service
                        </Link>
                        {" "}(version {TERMS_VERSION}).
                      </span>
                    </label>
                    <label className="flex items-start gap-3 text-[14px] text-equine-ink cursor-pointer">
                      <input type="checkbox" checked={acceptPrivacy} disabled={termsShut}
                        onChange={(e) => setAcceptPrivacy(e.target.checked)} className="mt-0.5" data-testid="accept-privacy" />
                      <span data-testid="accept-privacy-label">
                        I agree to the EquineSync{" "}
                        <Link to="/privacy" target="_blank" rel="noopener noreferrer" className="text-equine-ink underline" data-testid="accept-privacy-link">
                          Privacy Policy
                        </Link>
                        {" "}(version {PRIVACY_VERSION}).
                      </span>
                    </label>
                  </div>
                )}
                {/* Shown whether or not the page asked: a page loaded before the switch went on, or answered by an
                    older server mid-deploy, sent no versions and is refused for them; a reload brings the boxes. */}
                {termsError && (
                  <div className="text-[14px]" role="alert" data-testid="accept-terms-error">
                    <div className="text-equine-clay font-medium">{termsError.words}</div>
                    {termsError.next && (
                      // A plain link, so the browser fetches the page again.
                      <a href={termsError.next} className="mt-2 inline-block text-equine-ink underline" data-testid="accept-terms-reload">Reload This Page</a>
                    )}
                  </div>
                )}
                <button disabled={submitting || termsShut || (asksTerms && !(acceptTerms && acceptPrivacy))} data-testid="accept-submit" className={`${BUTTON_PRIMARY} w-full min-h-[48px] text-[15px] disabled:opacity-60`}>
                  <ShieldCheck className="w-4 h-4" /> {submitting ? "Setting Up…" : "Accept & Enter the Barn"}
                </button>
                <div className="text-[15px] text-equine-inkMuted text-center">This invitation expires on {fmtDate(invite.expires_at)}.</div>
              </form>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
