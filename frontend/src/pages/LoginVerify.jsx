// G1 WS-E (ES-FEAT-IDENTITY-004): the second-factor step of the customer sign-in, on its own page at /login/verify.
// Login.jsx sends a person here when the server answers the password or Google step with mfa_required, and hands over
// the challenge, whether the device may be remembered, and returnTo, in router state only. This page takes the sign-in
// page's history entry (replace), reads that state once and takes it out of the entry, so a typed URL, a bookmark, a
// new tab, a reload or Forward finds no challenge and goes to the sign-in page. Start Over is unavailable while a code
// is being checked: that request may still sign the person in.
import React, { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { AccountPanel } from "../components/AccountShell";
import { Logo } from "../components/Logo";
import { BUTTON_PRIMARY } from "../lib/siteButtons";
import { resolveLoginReturnPath } from "../lib/roleLanding";
import { SIGN_IN_PANEL } from "../lib/landingContent";
import { LOGIN_PATH, LOGIN_VERIFY_PATH, challengeEnded, signInErrorText } from "../lib/signInCodeStep";

const readHandover = (state) => (typeof state?.challenge === "string" && state.challenge
  ? {
    challenge: state.challenge,
    // The box shows unless the server said this account is never remembered (a platform role).
    canRemember: state.canRemember !== false,
    returnTo: typeof state.returnTo === "string" ? state.returnTo : undefined,
  }
  : null);

export default function LoginVerify() {
  const { verifyMfa, user } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [handover] = useState(() => readHandover(location.state));
  const requestedPath = handover?.returnTo;
  const [code, setCode] = useState("");
  const [rememberDevice, setRememberDevice] = useState(true);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const signingIn = useRef(false);

  useEffect(() => {
    // An existing session uses its normal role/setup landing, as on the sign-in page.
    // Only this page's own code completion may consume returnTo.
    if (user && !signingIn.current) {
      navigate(resolveLoginReturnPath(user, null), { replace: true });
      return;
    }
    if (!handover) {
      navigate(LOGIN_PATH, { replace: true });
      return;
    }
    if (location.state) navigate(LOGIN_VERIFY_PATH, { replace: true, state: null });
  }, [user, handover, location.state, navigate]);

  // Back to the sign-in page, keeping where the sign-in was headed.
  const toSignIn = (notice) => {
    const state = { ...(requestedPath ? { returnTo: requestedPath } : {}), ...(notice ? { notice } : {}) };
    navigate(LOGIN_PATH, { replace: true, state: Object.keys(state).length ? state : null });
  };
  // A press while a code is being checked does nothing: that check may still finish the sign-in.
  const startOver = () => {
    if (signingIn.current) return;
    toSignIn();
  };

  const submit = async (e) => {
    if (e?.preventDefault) e.preventDefault();
    if (signingIn.current || !handover) return;
    signingIn.current = true;
    setErr(""); setLoading(true);
    try {
      const u = await verifyMfa(handover.challenge, code, handover.canRemember && rememberDevice);
      navigate(resolveLoginReturnPath(u, requestedPath), { replace: true });
    } catch (err2) {
      signingIn.current = false;
      const msg = signInErrorText(err2);
      // An expired, spent or locked challenge cannot take another code: back to the sign-in page with the reason.
      if (challengeEnded(err2?.response?.status, msg)) {
        toSignIn(msg);
        return;
      }
      setErr(msg);
      setLoading(false);
    }
  };

  if (!handover) return null;

  return (
    <div className="es-light min-h-screen w-full min-w-0 grid grid-cols-1 lg:grid-cols-2 bg-equine-black">
      <AccountPanel eyebrow={SIGN_IN_PANEL.eyebrow}
        title={<>{SIGN_IN_PANEL.title[0]}<em className="es-hero-accent">{SIGN_IN_PANEL.title[1]}</em>{SIGN_IN_PANEL.title[2]}</>}>
        {SIGN_IN_PANEL.body}
      </AccountPanel>

      {/* Right form */}
      <div className="min-w-0 flex items-center justify-center px-4 py-12 sm:px-6 lg:px-8">
        <div className="w-full min-w-0 max-w-md [overflow-wrap:anywhere]">
          <div className="es-logo-frame lg:hidden mb-10 [&_.es-tagline]:whitespace-nowrap"><Logo /></div>
          <div className="label-eyebrow mb-4">Sign In</div>
          <h1 className="es-page-title text-equine-ink">Enter Your Code</h1>
          <p className="es-body mt-3 text-equine-inkMuted">Open your authenticator app and enter the code it shows.</p>

          <form onSubmit={submit} className="mt-8 space-y-5" data-testid="login-verify-form">
            <div data-testid="login-mfa">
              <label htmlFor="login-mfa-code" className="label-eyebrow block mb-2">Code from your authenticator app</label>
              <p id="login-mfa-hint" className="es-label text-equine-inkMuted mb-2">6 digits, or a recovery code</p>
              <input id="login-mfa-code" type="text" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} autoFocus
                aria-describedby="login-mfa-hint" data-testid="login-mfa-code" className="input-field min-w-0" />
              {handover.canRemember && <label className="es-label flex items-start gap-2 mt-3 text-equine-ink">
                <input type="checkbox" checked={rememberDevice} onChange={(e) => setRememberDevice(e.target.checked)} data-testid="login-mfa-remember" className="h-4 w-4 shrink-0 mt-0.5" />
                Remember this device for 30 days
              </label>}
              <div className="es-label text-equine-inkMuted mt-2">Lost the app? A recovery code works once. <button type="button" onClick={startOver} disabled={loading} className="underline disabled:opacity-60 disabled:no-underline" data-testid="login-mfa-back">Start Over</button></div>
            </div>
            {err && <div className="es-label text-equine-clay" data-testid="login-error">{err}</div>}
            <button type="submit" disabled={loading || !code.trim()} data-testid="login-submit"
              className={`${BUTTON_PRIMARY} min-h-[48px] text-[15px] w-full disabled:opacity-60`}>
              {loading ? "Signing In…" : "Verify Code"}
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
