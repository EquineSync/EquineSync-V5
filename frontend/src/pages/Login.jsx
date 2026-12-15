import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import brandHorse from "../assets/brand/icon_horse_frost.png";
import { useAuth } from "../context/AuthContext";
import { Link, useLocation, useNavigate } from "react-router-dom";
import GoogleAccountAction from "../components/GoogleAccountAction";
import { Logo } from "../components/Logo";
import { PasswordInput } from "../components/PasswordInput";
import { api } from "../lib/api";
import { resolveLoginReturnPath } from "../lib/roleLanding";
import { GUARDIAN_MANAGED_MESSAGE } from "../lib/guardianManaged";
import { BRAND_FOOTLINE, SIGN_IN_PANEL } from "../lib/landingContent";
import { recentLinkSentence, tooManyMessage } from "../lib/tooManyRequests";

export default function Login() {
  const { login, loginWithGoogle, verifyMfa, user } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const requestedPath = location.state?.returnTo;
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  // A session that ended because a guardian now manages this child's login says so here (lib/guardianManaged.js).
  const [err, setErr] = useState(location.state?.notice === GUARDIAN_MANAGED_MESSAGE ? GUARDIAN_MANAGED_MESSAGE : "");
  const [loading, setLoading] = useState(false);
  const [chooserGeneration, setChooserGeneration] = useState(0);
  const signingIn = useRef(false);
  const googleExchange = useRef(null);
  useLayoutEffect(() => () => googleExchange.current?.abort(), []);
  // G1 WS-E (ES-FEAT-IDENTITY-004): second-factor step
  const [mfa, setMfa] = useState(null);
  const [rememberDevice, setRememberDevice] = useState(true);
  const [code, setCode] = useState("");
  const [showForgot, setShowForgot] = useState(false);
  const [forgotEmail, setForgotEmail] = useState("");
  const [forgotSent, setForgotSent] = useState(false);
  const [forgotLinkNote, setForgotLinkNote] = useState("");
  const [forgotLoading, setForgotLoading] = useState(false);
  const [forgotError, setForgotError] = useState("");
  const sendingForgot = useRef(false);

  const sendForgot = async (e) => {
    e.preventDefault();
    if (sendingForgot.current) return;
    sendingForgot.current = true;
    setForgotError("");
    setForgotLoading(true);
    try {
      const sent = await api.post("/auth/forgot-password", { email: forgotEmail || email });
      setForgotLinkNote(recentLinkSentence(sent?.data, "reset"));
      setForgotSent(true);
    } catch (err) {
      setForgotError(tooManyMessage(err, null) || "We couldn't confirm your reset request. Please try again.");
    } finally {
      sendingForgot.current = false;
      setForgotLoading(false);
    }
  };

  useEffect(() => {
    // Back may revisit an older login history entry with a retained returnTo.
    // Only this page's fresh password/MFA completion may consume that target.
    // An existing session uses its normal role/setup landing instead.
    if (user && !signingIn.current) navigate(resolveLoginReturnPath(user, null), { replace: true });
  }, [user, navigate]);

  const submit = async (e, googleProof) => {
    if (e?.preventDefault) e.preventDefault();
    if (signingIn.current) return;
    signingIn.current = true;
    const exchange = googleProof ? new AbortController() : null;
    googleExchange.current = exchange;
    if (!googleProof) setChooserGeneration(generation => generation + 1);
    setErr(""); setLoading(true);
    try {
      if (mfa) {
        const u = await verifyMfa(mfa.challenge, code, rememberDevice);
        navigate(resolveLoginReturnPath(u, requestedPath), { replace: true });
        return;
      }
      const u = googleProof
        ? await loginWithGoogle(googleProof.credential, googleProof.nonce, exchange.signal)
        : await login(email, password);
      if (exchange?.signal.aborted) return;
      if (u?.mfa_required) {
        signingIn.current = false;
        setMfa({ challenge: u.challenge, fromGoogle: Boolean(googleProof) });
        setCode("");
        return;
      }
      navigate(resolveLoginReturnPath(u, requestedPath), { replace: true });
    } catch (err2) {
      if (exchange?.signal.aborted) return;
      signingIn.current = false;
      const d = err2?.response?.data?.detail;
      const msg =
        typeof d === "string"
          ? d
          : Array.isArray(d)
          ? d.map((x) => x?.msg).filter(Boolean).join(", ")
          : "Sign in failed";
      setErr(msg);
    } finally {
      if (googleExchange.current === exchange) googleExchange.current = null;
      if (!exchange?.signal.aborted) setLoading(false);
    }
  };

  return (
    <div className="min-h-screen w-full min-w-0 grid grid-cols-1 lg:grid-cols-2 bg-equine-black">
      {/* Left visual */}
      <div className="relative hidden min-w-0 lg:block bg-equine-navy">
        <img
          src={brandHorse}
          alt=""
          aria-hidden="true"
          className="absolute inset-0 m-auto w-2/3 max-w-md object-contain opacity-20"
        />
        <div className="absolute inset-0 bg-gradient-to-br from-equine-navy via-equine-navy/85 to-equine-navyDeep" />
        <div className="relative z-10 h-full min-w-0 flex flex-col justify-between gap-8 p-8 xl:p-12 text-white [overflow-wrap:anywhere]">
          <div className="es-logo-frame"><Logo onNavy /></div>
          <div className="min-w-0 max-w-md">
            <div className="es-label text-equine-icyLight mb-5">{SIGN_IN_PANEL.eyebrow}</div>
            <h2 className="es-display text-white">
              {SIGN_IN_PANEL.title[0]}<em className="es-hero-accent">{SIGN_IN_PANEL.title[1]}</em>{SIGN_IN_PANEL.title[2]}
            </h2>
            <p className="es-body mt-6 text-white/85 leading-relaxed">{SIGN_IN_PANEL.body}</p>
          </div>
          <div className="es-label text-equine-icyLight">© <span className="normal-case">EquineSync</span> · {BRAND_FOOTLINE}</div>
        </div>
      </div>

      {/* Right form */}
      <div className="min-w-0 flex items-center justify-center px-4 py-12 sm:px-6 lg:px-8">
        <div className="w-full min-w-0 max-w-md [overflow-wrap:anywhere]">
          <div className="es-logo-frame lg:hidden mb-10"><Logo /></div>
          <div className="label-eyebrow mb-4">Sign in</div>
          <h1 className="es-page-title text-equine-ivory">Welcome back</h1>
          <p className="es-body mt-3 text-equine-silver">Access your stable operations dashboard.</p>

          <form onSubmit={submit} className="mt-8 space-y-5" data-testid="login-form">
            {!mfa?.fromGoogle && <>
              <div>
                <label htmlFor="login-email" className="label-eyebrow block mb-2">Email</label>
                <input
                  type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required
                  id="login-email" data-testid="login-email"
                  className="input-field min-w-0"
                />
              </div>
              <div>
                <label htmlFor="login-password" className="label-eyebrow block mb-2">Password</label>
                <PasswordInput
                  autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required
                  id="login-password" data-testid="login-password"
                  className="input-field min-w-0"
                />
                <div className="flex justify-end mt-2">
                  <button
                    type="button"
                    onClick={() => { setForgotEmail(email); setShowForgot((v) => !v); setForgotSent(false); setForgotError(""); }}
                    disabled={forgotLoading}
                    data-testid="forgot-password-link"
                    className="es-label text-equine-silver hover:text-equine-ivory transition-colors"
                  >
                    Forgot your password?
                  </button>
                </div>
              </div>
            </>}
            {mfa && (
              <div data-testid="login-mfa">
                <label htmlFor="login-mfa-code" className="label-eyebrow block mb-2">Code from your authenticator app</label>
                <p id="login-mfa-hint" className="es-label text-equine-silver mb-2">6 digits, or a recovery code</p>
                <input id="login-mfa-code" type="text" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} autoFocus
                  aria-describedby="login-mfa-hint" data-testid="login-mfa-code" className="input-field min-w-0" />
                <label className="es-label flex items-start gap-2 mt-3 text-equine-ivory">
                  <input type="checkbox" checked={rememberDevice} onChange={(e) => setRememberDevice(e.target.checked)} data-testid="login-mfa-remember" className="h-4 w-4 shrink-0 mt-0.5" />
                  Remember this device for 30 days
                </label>
                <div className="es-label text-equine-silver mt-2">Lost the app? A recovery code works once. <button type="button" onClick={() => { setMfa(null); setCode(""); }} className="underline" data-testid="login-mfa-back">Start over</button></div>
              </div>
            )}
            {err && <div className="es-label text-equine-clay" data-testid="login-error">{err}</div>}
            <button type="submit" onClick={submit} disabled={loading || (mfa && !code.trim())} data-testid="login-submit"
              className="btn-primary es-label w-full disabled:opacity-60">
              {loading ? "Signing in…" : mfa ? "Verify code" : "Enter the barn"}
            </button>
          </form>

          {!mfa && !loading && !user && <GoogleAccountAction key={chooserGeneration}
            onCredential={(credential, nonce) => submit(null, { credential, nonce })} />}

          {!mfa?.fromGoogle && showForgot && (
            <div className="mt-5 p-4 rounded-xl border border-equine-graphite/40 bg-equine-soft/40" data-testid="forgot-panel">
              {forgotSent ? (
                <p className="es-body text-equine-silver" data-testid="forgot-sent">
                  Request accepted. If an account exists for that email, check your inbox for password reset instructions.{forgotLinkNote}
                </p>
              ) : (
                <form onSubmit={sendForgot} className="space-y-3">
                  <label htmlFor="forgot-email" className="label-eyebrow block">Reset your password</label>
                  <input
                    type="email" value={forgotEmail} onChange={(e) => setForgotEmail(e.target.value)}
                    disabled={forgotLoading}
                    required placeholder="you@your-domain.com" id="forgot-email" data-testid="forgot-email"
                    className="input-field min-w-0 placeholder:text-equine-silver"
                  />
                  {forgotError && <p role="alert" className="es-label text-equine-clay">{forgotError}</p>}
                  <button
                    type="submit" disabled={forgotLoading} data-testid="forgot-submit"
                    className="btn-primary es-label w-full disabled:opacity-60"
                  >
                    {forgotLoading ? "Sending…" : "Send reset link"}
                  </button>
                </form>
              )}
            </div>
          )}

          <div className="mt-10 pt-6 border-t border-equine-hairline">
            <div className="label-eyebrow mb-3">New to <span className="normal-case">EquineSync</span>?</div>
            <p className="es-body text-equine-silver leading-relaxed">
              Choose the path that fits you, then create your username and password with the critical setup details for your account.
            </p>
            <Link
              to="/enroll"
              className="es-label mt-4 inline-flex items-center justify-center w-full bg-equine-lavenderSoft text-equine-navyDeep hover:bg-white transition-colors px-5 py-3 rounded-full"
              data-testid="login-join-link"
            >
              Join EquineSync
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
