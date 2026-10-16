import React, { useEffect, useRef, useState } from "react";
import brandHorse from "../assets/brand/icon_horse_frost.png";
import { useAuth } from "../context/AuthContext";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { Logo } from "../components/Logo";
import { api } from "../lib/api";
import { resolveLoginReturnPath } from "../lib/roleLanding";

export default function Login() {
  const { login, verifyMfa, user } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const requestedPath = location.state?.returnTo;
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const signingIn = useRef(false);
  // G1 WS-E (ES-FEAT-IDENTITY-004): second-factor step
  const [mfa, setMfa] = useState(null);
  const [rememberDevice, setRememberDevice] = useState(true);
  const [code, setCode] = useState("");
  const [showForgot, setShowForgot] = useState(false);
  const [forgotEmail, setForgotEmail] = useState("");
  const [forgotSent, setForgotSent] = useState(false);
  const [forgotLoading, setForgotLoading] = useState(false);

  const sendForgot = async (e) => {
    e.preventDefault();
    setForgotLoading(true);
    try {
      await api.post("/auth/forgot-password", { email: forgotEmail || email });
    } catch {
      // Uniform response — never reveal whether the account exists.
    } finally {
      setForgotSent(true);
      setForgotLoading(false);
    }
  };

  useEffect(() => {
    // Back may revisit an older login history entry with a retained returnTo.
    // Only this page's fresh password/MFA completion may consume that target.
    // An existing session uses its normal role/setup landing instead.
    if (user && !signingIn.current) navigate(resolveLoginReturnPath(user, null), { replace: true });
  }, [user, navigate]);

  const submit = async (e) => {
    if (e?.preventDefault) e.preventDefault();
    if (signingIn.current) return;
    signingIn.current = true;
    setErr(""); setLoading(true);
    try {
      if (mfa) {
        const u = await verifyMfa(mfa.challenge, code, rememberDevice);
        navigate(resolveLoginReturnPath(u, requestedPath), { replace: true });
        return;
      }
      const u = await login(email, password);
      if (u?.mfa_required) { signingIn.current = false; setMfa({ challenge: u.challenge }); setCode(""); return; }
      navigate(resolveLoginReturnPath(u, requestedPath), { replace: true });
    } catch (err2) {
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
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen w-full grid lg:grid-cols-2 bg-equine-black">
      {/* Left visual */}
      <div className="relative hidden lg:block bg-equine-navy">
        <img
          src={brandHorse}
          alt=""
          aria-hidden="true"
          className="absolute inset-0 m-auto w-2/3 max-w-md object-contain opacity-20"
        />
        <div className="absolute inset-0 bg-gradient-to-br from-equine-navy via-equine-navy/85 to-equine-navyDeep" />
        <div className="relative z-10 h-full flex flex-col justify-between p-12 text-white">
          <Logo onNavy />
          <div className="max-w-md">
            <div className="text-[10.5px] tracking-[0.28em] uppercase text-equine-icyLight font-semibold mb-5">An operating system for the modern barn</div>
            <h2 className="font-display text-5xl xl:text-6xl leading-[1.05] text-white">
              Quiet precision.<br/>Operational mastery.
            </h2>
            <p className="mt-6 text-equine-silver/85 text-[15px] leading-relaxed">
              EquineSync unites horse care, training, billing, and owner communication in one polished operating layer built for elite show barns, rehab facilities, and private equestrian operations.
            </p>
          </div>
          <div className="text-[11px] tracking-[0.22em] uppercase text-equine-icyLight/55">© <span className="normal-case">EquineSync</span> · Crafted for elite equestrian operations</div>
        </div>
      </div>

      {/* Right form */}
      <div className="flex items-center justify-center px-6 py-12">
        <div className="w-full max-w-md">
          <div className="lg:hidden mb-10"><Logo /></div>
          <div className="label-eyebrow mb-4">Sign in</div>
          <h1 className="font-display text-4xl text-equine-ivory leading-none">Welcome back</h1>
          <p className="mt-3 text-equine-silver">Access your stable operations dashboard.</p>

          <form onSubmit={submit} className="mt-8 space-y-5" data-testid="login-form">
            <div>
              <label className="label-eyebrow block mb-2">Email</label>
              <input
                type="email" value={email} onChange={(e) => setEmail(e.target.value)} required
                data-testid="login-email"
                className="input-field"
              />
            </div>
            <div>
              <label className="label-eyebrow block mb-2">Password</label>
              <input
                type="password" value={password} onChange={(e) => setPassword(e.target.value)} required
                data-testid="login-password"
                className="input-field"
              />
              <div className="flex justify-end mt-2">
                <button
                  type="button"
                  onClick={() => { setForgotEmail(email); setShowForgot((v) => !v); setForgotSent(false); }}
                  data-testid="forgot-password-link"
                  className="text-[12px] text-equine-silver hover:text-equine-ivory transition-colors"
                >
                  Forgot your password?
                </button>
              </div>
            </div>
            {mfa && (
              <div data-testid="login-mfa">
                <label className="label-eyebrow block mb-2">Code from your authenticator app</label>
                <input type="text" inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)} autoFocus
                  placeholder="6 digits, or a recovery code" data-testid="login-mfa-code" className="input-field" />
                <label className="flex items-center gap-2 mt-3 text-[13px] text-equine-ivory">
                  <input type="checkbox" checked={rememberDevice} onChange={(e) => setRememberDevice(e.target.checked)} data-testid="login-mfa-remember" className="h-4 w-4" />
                  Remember this device for 30 days
                </label>
                <div className="text-[12px] text-equine-silver/70 mt-2">Lost the app? A recovery code works once. <button type="button" onClick={() => { setMfa(null); setCode(""); }} className="underline" data-testid="login-mfa-back">Start over</button></div>
              </div>
            )}
            {err && <div className="text-equine-clay text-sm" data-testid="login-error">{err}</div>}
            <button type="submit" onClick={submit} disabled={loading || (mfa && !code.trim())} data-testid="login-submit"
              className="btn-primary w-full disabled:opacity-60">
              {loading ? "Signing in…" : mfa ? "Verify code" : "Enter the barn"}
            </button>
          </form>

          {showForgot && (
            <div className="mt-5 p-4 rounded-xl border border-equine-graphite/40 bg-equine-soft/40" data-testid="forgot-panel">
              {forgotSent ? (
                <p className="text-[13px] text-equine-silver" data-testid="forgot-sent">
                  If an account exists for that email, a password reset link is on its way. Please check your inbox.
                </p>
              ) : (
                <form onSubmit={sendForgot} className="space-y-3">
                  <div className="label-eyebrow">Reset your password</div>
                  <input
                    type="email" value={forgotEmail} onChange={(e) => setForgotEmail(e.target.value)}
                    required placeholder="you@your-domain.com" data-testid="forgot-email"
                    className="input-field"
                  />
                  <button
                    type="submit" disabled={forgotLoading} data-testid="forgot-submit"
                    className="btn-primary w-full disabled:opacity-60"
                  >
                    {forgotLoading ? "Sending…" : "Send reset link"}
                  </button>
                </form>
              )}
            </div>
          )}

          <div className="mt-10 pt-6 border-t border-equine-hairline">
            <div className="label-eyebrow mb-3">New to <span className="normal-case">EquineSync</span>?</div>
            <p className="text-[13px] text-equine-silver leading-relaxed">
              Choose the path that fits you, then create your username and password with the critical setup details for your account.
            </p>
            <Link
              to="/enroll"
              className="mt-4 inline-flex items-center justify-center w-full bg-equine-lavenderSoft text-equine-navyDeep hover:bg-white transition-colors px-5 py-3 text-[13px] tracking-wide font-medium rounded-full"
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
