/**
 * AdminLoginVerify — the code step of the admin sign-in, at
 * /admin/portal/login/verify. Like /admin/portal/login it sits outside
 * AdminLayout, so the gate redirect cannot loop.
 *
 * AdminLogin sends a person here when `POST /api/auth/login` answers
 * mfa_required, and hands over the challenge and the safe redirect in router
 * state only (never the URL, a query string or storage). This page takes the
 * sign-in page's history entry (replace), reads that state once and takes it
 * out of the entry: a typed URL, a bookmark, a new tab, a reload or Forward
 * finds no challenge and goes to the sign-in page.
 *
 * Kept from the single-page sign-in (P01-C, P01-D):
 * - the code completes `POST /api/auth/mfa/verify` with remember_device=false:
 *   this surface never creates a remembered device, and the server never
 *   accepts one for a platform role (D-03 (2));
 * - a wrong code stays here with the server's message;
 * - an expired or spent challenge (401 "Sign in again") or a locked one (423)
 *   cannot take another code: back to the sign-in page, which shows the message
 *   and keeps the redirect;
 * - Start over is unavailable while a verification is in flight: that request
 *   still owns the session it may establish (Codex R-415-01);
 * - a signed-in account without a valid platform_role sees AdminForbidden,
 *   whatever the redirect says.
 */
import React, { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { ShieldCheck, AlertOctagon } from "lucide-react";
import { useAuth } from "../../context/AuthContext";
import { isPlatformAdmin } from "../../lib/permissions";
import { challengeEnded, signInErrorText } from "../../lib/signInCodeStep";
import AdminForbidden from "./AdminForbidden";
import { ADMIN_HOME, ADMIN_INPUT_CLASS, ADMIN_LOGIN, ADMIN_LOGIN_VERIFY, safeRedirectTarget } from "./AdminLogin";

// The redirect is checked again here: router state is never trusted as a target.
const readHandover = (state) => (typeof state?.challenge === "string" && state.challenge
  ? { challenge: state.challenge, target: safeRedirectTarget(state.redirect) }
  : null);

const signInPath = (target) => (target === ADMIN_HOME ? ADMIN_LOGIN : `${ADMIN_LOGIN}?redirect=${encodeURIComponent(target)}`);

export default function AdminLoginVerify() {
  const { verifyMfa, user, loading: authLoading } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [handover] = useState(() => readHandover(location.state));
  const [code, setCode] = useState("");
  const [err, setErr] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!handover) {
      navigate(ADMIN_LOGIN, { replace: true });
      return;
    }
    if (location.state) navigate(ADMIN_LOGIN_VERIFY, { replace: true, state: null });
  }, [handover, location.state, navigate]);

  if (!handover) return null;

  if (!authLoading && user && !isPlatformAdmin(user)) {
    return <AdminForbidden user={user} />;
  }

  // Back to the sign-in page, keeping the redirect.
  const toSignIn = (notice) => navigate(signInPath(handover.target), { replace: true, state: notice ? { notice } : null });

  // Abandon the challenge. Not while a verification is in flight (Codex R-415-01).
  const startOver = () => {
    if (submitting) return;
    toSignIn();
  };

  const submit = async (e) => {
    if (e?.preventDefault) e.preventDefault();
    if (submitting) return;
    setErr("");
    setSubmitting(true);
    try {
      const u = await verifyMfa(handover.challenge, code.trim(), false);
      // A session exists now. A platform role goes where the visit was headed;
      // anyone else stays here, where the forbidden branch above renders.
      if (isPlatformAdmin(u)) {
        navigate(handover.target, { replace: true });
        return;
      }
      setSubmitting(false);
    } catch (err2) {
      const msg = signInErrorText(err2);
      if (challengeEnded(err2?.response?.status, msg)) {
        toSignIn(msg);
        return;
      }
      setErr(msg);
      setSubmitting(false);
    }
  };

  return (
    <div
      className="min-h-screen bg-equinesync-dark text-equinesync-onDark flex items-center justify-center px-4"
      data-testid="admin-login-verify-page"
    >
      <div className="w-full max-w-md">
        <div className="text-center mb-8">
          <div
            className="w-12 h-12 mx-auto rounded-full bg-equinesync-darkLift flex items-center justify-center"
            aria-hidden="true"
          >
            <ShieldCheck className="w-5 h-5 text-equinesync-lilac" strokeWidth={1.6} />
          </div>
          <div className="mt-5 text-[14px] tracking-[0.36em] text-equinesync-lilac">
            Admin Portal
          </div>
          {/* Its own colour: the global h1 rule sets --ink (dark), which measured 1.08:1 on this graphite page. */}
          <h1 className="mt-2 font-display text-3xl tracking-tight font-medium text-equinesync-onDark">
            Enter Your Code
          </h1>
          <p className="mt-3 text-[14px] text-equinesync-onDark/60 max-w-sm mx-auto">
            Open your authenticator app and enter the code it shows.
          </p>
        </div>

        <form
          onSubmit={submit}
          data-testid="admin-login-verify-form"
          className="rounded-2xl bg-equinesync-darkLift/40 backdrop-blur p-6 border border-white/5 space-y-4"
        >
          <div data-testid="admin-login-mfa">
            <label
              htmlFor="admin-login-mfa-code"
              className="text-[14px] tracking-[0.22em] uppercase text-equinesync-onDark/60"
            >
              Authenticator code
            </label>
            <input
              id="admin-login-mfa-code"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              required
              autoFocus
              value={code}
              onChange={(e) => setCode(e.target.value)}
              data-testid="admin-login-mfa-code"
              className={ADMIN_INPUT_CLASS}
              placeholder="6 digits, or a recovery code"
            />
            <div className="mt-2 text-[14px] text-equinesync-onDark/60">
              Lost the app? A recovery code works once.{" "}
              <button
                type="button"
                onClick={startOver}
                disabled={submitting}
                data-testid="admin-login-mfa-back"
                className="underline text-equinesync-lilac hover:text-equinesync-onDark disabled:opacity-60 disabled:no-underline"
              >
                Start over
              </button>
            </div>
          </div>

          {err && (
            <div
              data-testid="admin-login-error"
              className="rounded-lg border border-white/10 bg-equinesync-dark/60 px-3.5 py-2.5 text-[14px] text-equinesync-onDark/85 inline-flex items-center gap-2"
            >
              <AlertOctagon className="w-3.5 h-3.5 text-equinesync-lilac" />
              {err}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting || !code.trim()}
            data-testid="admin-login-submit"
            className="w-full rounded-lg bg-equinesync-lilac text-equinesync-onLilac font-medium px-4 py-2.5 text-[14px] tracking-wide hover:bg-equinesync-lilac/90 disabled:opacity-60"
          >
            {submitting ? "Signing in…" : "Verify code"}
          </button>
        </form>
      </div>
    </div>
  );
}
