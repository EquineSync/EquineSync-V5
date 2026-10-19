/**
 * AdminLogin — dedicated entry route at /admin/portal/login.
 *
 * Uses the EXISTING `POST /api/auth/login` and `POST /api/auth/mfa/verify`
 * (no separate admin auth backend, no admin password store). P01-C
 * (ADM-003 part 1): when the account has a second factor the page asks for
 * the code and completes the challenge; after sign-in it honours a safe
 * internal `?redirect=` (the path AdminLayout sends when an unauthenticated
 * visit is bounced here). This page never creates a remembered device.
 * Since P01-D (decision D-03) the server ignores a saved device token for a
 * platform-role account and always challenges; the earlier note that the
 * server "may accept" a forwarded device token is historical.
 *
 * P01-D (R-465-05): a signed-in platform user whose privileged session the
 * server refused (`user.privileged_session.ok === false`: expired, revoked,
 * unproven or not yet enrolled) is NOT bounced back to the portal. This page
 * shows the credential form with the reason; submitting it first ends the
 * refused sign-in through AuthContext.logout, then signs in with password
 * and code, so the new session is the one that holds the proof.
 *
 * Access rule unchanged: a signed-in user without a valid platform_role
 * sees AdminForbidden here, whatever the redirect says.
 *
 * Visual: graphite background, lilac accents, minimal — clearly a
 * platform surface, not the customer login.
 */
import React, { useEffect, useMemo, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { ShieldCheck, AlertOctagon } from "lucide-react";
import { useAuth } from "../../context/AuthContext";
import { isPlatformAdmin } from "../../lib/permissions";
import AdminForbidden from "./AdminForbidden";

export const ADMIN_HOME = "/admin/portal/dashboard";
const ADMIN_LOGIN = "/admin/portal/login";
// A redirect is honoured only when it is a plain path inside the portal:
// no scheme, no host (so no "//"), no dot segments, no query or fragment,
// and not the login page itself. Anything else lands on the dashboard.
const SAFE_REDIRECT = /^\/admin\/portal(?:\/[A-Za-z0-9_-]+)*\/?$/;

export function safeRedirectTarget(raw) {
  if (typeof raw !== "string" || !raw) return ADMIN_HOME;
  if (!SAFE_REDIRECT.test(raw) || raw.startsWith("//")) return ADMIN_HOME;
  const normalised = raw.length > 1 ? raw.replace(/\/+$/, "") : raw;
  if (normalised === ADMIN_LOGIN || normalised === "/admin/portal") return ADMIN_HOME;
  return normalised;
}

function errorMessage(err) {
  const d = err?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map((x) => x?.msg).filter(Boolean).join(", ") || "Sign in failed";
  return "Sign in failed";
}

const REFUSED_TEXT = {
  enrolment_required: "This account must enrol an authenticator app before it can use the admin portal.",
  expired_idle: "Your admin session expired after 30 minutes without activity.",
  expired_absolute: "Your admin session reached its 12-hour limit.",
  revoked: "Your admin session has ended.",
  mfa_not_proven: "Your current sign-in did not complete the second factor.",
  no_session: "Your current sign-in has no admin session.",
  no_verdict: "Your current sign-in has no admin session.",
};

export default function AdminLogin() {
  const { login, verifyMfa, logout, user, loading: authLoading } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const target = useMemo(
    () => safeRedirectTarget(new URLSearchParams(location.search || "").get("redirect")),
    [location.search],
  );
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [mfa, setMfa] = useState(null); // { challenge } while the second factor is pending
  const [code, setCode] = useState("");
  const [err, setErr] = useState("");
  const [submitting, setSubmitting] = useState(false);

  // The server's verdict on the current sign-in, as /auth/me or the sign-in
  // response reported it. A refused verdict keeps the form on screen.
  const refusedCode = user && isPlatformAdmin(user) && user.privileged_session && user.privileged_session.ok === false
    ? (user.privileged_session.code || "no_session") : null;

  // Already authenticated with a valid platform_role on an ok (or unreported)
  // privileged session → go where the visit was headed.
  useEffect(() => {
    if (!authLoading && user && isPlatformAdmin(user) && !refusedCode) {
      navigate(target, { replace: true });
    }
  }, [authLoading, user, navigate, target, refusedCode]);

  // Authenticated but not platform → show forbidden right here so
  // they understand exactly why this entry point isn't open to them.
  if (!authLoading && user && !isPlatformAdmin(user)) {
    return <AdminForbidden user={user} />;
  }

  // A session exists now. A platform role goes where the visit was headed;
  // anyone else stays here, where the forbidden branch above renders.
  const finish = (u) => {
    if (isPlatformAdmin(u)) {
      navigate(target, { replace: true });
      return;
    }
    setSubmitting(false);
  };

  // Abandon the challenge. Not while a verification is in flight: that request
  // still owns the session it may establish, so the code step stays until it
  // settles (Codex R-415-01).
  const startOver = () => {
    if (submitting) return;
    setMfa(null);
    setCode("");
    setErr("");
  };

  const submit = async (e) => {
    if (e?.preventDefault) e.preventDefault();
    setErr("");
    setSubmitting(true);
    try {
      if (mfa) {
        // Second step. This page never creates a remembered device (it passes
        // remember_device=false); the server never accepts one for a platform
        // role (D-03 (2)).
        const u = await verifyMfa(mfa.challenge, code.trim(), false);
        finish(u);
        return;
      }
      if (refusedCode) {
        // End the refused sign-in first (refresh token and privileged session
        // revoked server-side), so the sign-in below is a fresh session. A
        // logout the dirty-work guard refuses keeps the form up with the reason.
        const ended = await logout();
        if (ended === false) {
          setErr("The current sign-in could not be ended yet. Finish or save what you were doing, then try again.");
          setSubmitting(false);
          return;
        }
      }
      const u = await login(email, password);
      if (u?.mfa_required) {
        // The account has a second factor; no session yet.
        setMfa({ challenge: u.challenge });
        setCode("");
        setSubmitting(false);
        return;
      }
      finish(u);
    } catch (err2) {
      const status = err2?.response?.status;
      const msg = errorMessage(err2);
      // An expired or spent challenge (401 "Sign in again") or a locked challenge
      // (423) cannot be retried with another code: back to the first step.
      if (mfa && (status === 423 || msg === "Sign in again")) {
        setMfa(null);
        setCode("");
      }
      setErr(msg);
      setSubmitting(false);
    }
  };

  const inputClass =
    "mt-2 w-full rounded-lg bg-equinesync-graphite/60 border border-white/10 px-3.5 py-2.5 text-[14px] text-equinesync-frost placeholder-equinesync-frost/30 focus:outline-none focus:border-equinesync-lilac/40";

  return (
    <div
      className="min-h-screen bg-equinesync-graphite text-equinesync-frost flex items-center justify-center px-4"
      data-testid="admin-login-page"
    >
      <div className="w-full max-w-md">
        <div className="text-center mb-8">
          <div
            className="w-12 h-12 mx-auto rounded-full bg-equinesync-slate flex items-center justify-center"
            aria-hidden="true"
          >
            <ShieldCheck className="w-5 h-5 text-equinesync-lilac" strokeWidth={1.6} />
          </div>
          <div className="mt-5 text-[10px] tracking-[0.36em] text-equinesync-lilac">
            EquineSync
          </div>
          <h1 className="mt-2 font-display text-3xl tracking-tight font-light">
            Admin Portal
          </h1>
          <p className="mt-3 text-[13px] text-equinesync-frost/60 max-w-sm mx-auto">
            Platform administration access. Standard barn-admin accounts
            cannot sign in here — only users with a platform role.
          </p>
        </div>

        <form
          onSubmit={submit}
          data-testid="admin-login-form"
          className="rounded-2xl bg-equinesync-slate/40 backdrop-blur p-6 border border-white/5 space-y-4"
        >
          {refusedCode && !mfa && (
            <div role="status" data-testid="admin-login-reauth" data-code={refusedCode}
                 className="rounded-lg border border-equinesync-lilac/30 bg-equinesync-graphite/40 px-3.5 py-3 text-[13px] text-equinesync-frost/80">
              {REFUSED_TEXT[refusedCode] || "Your current sign-in cannot use the admin portal."} Sign in again with your
              password and a code from your authenticator app; the current sign-in ends when you do.
            </div>
          )}
          {!mfa && (
            <>
              <div>
                <label
                  htmlFor="admin-login-email"
                  className="text-[11px] tracking-[0.22em] uppercase text-equinesync-frost/60"
                >
                  Work email
                </label>
                <input
                  id="admin-login-email"
                  type="email"
                  required
                  autoFocus
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  data-testid="admin-login-email"
                  className={inputClass}
                  placeholder="you@equinesync.app"
                />
              </div>
              <div>
                <label
                  htmlFor="admin-login-password"
                  className="text-[11px] tracking-[0.22em] uppercase text-equinesync-frost/60"
                >
                  Password
                </label>
                <input
                  id="admin-login-password"
                  type="password"
                  required
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  data-testid="admin-login-password"
                  className={inputClass}
                  placeholder="••••••••"
                />
              </div>
            </>
          )}

          {mfa && (
            <div data-testid="admin-login-mfa">
              <label
                htmlFor="admin-login-mfa-code"
                className="text-[11px] tracking-[0.22em] uppercase text-equinesync-frost/60"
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
                className={inputClass}
                placeholder="6 digits, or a recovery code"
              />
              <div className="mt-2 text-[12px] text-equinesync-frost/60">
                Lost the app? A recovery code works once.{" "}
                <button
                  type="button"
                  onClick={startOver}
                  disabled={submitting}
                  data-testid="admin-login-mfa-back"
                  className="underline text-equinesync-lilac hover:text-equinesync-frost disabled:opacity-60 disabled:no-underline"
                >
                  Start over
                </button>
              </div>
            </div>
          )}

          {err && (
            <div
              data-testid="admin-login-error"
              className="rounded-lg border border-white/10 bg-equinesync-graphite/60 px-3.5 py-2.5 text-[12.5px] text-equinesync-frost/85 inline-flex items-center gap-2"
            >
              <AlertOctagon className="w-3.5 h-3.5 text-equinesync-lilac" />
              {err}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting || (mfa && !code.trim())}
            data-testid="admin-login-submit"
            className="w-full rounded-lg bg-equinesync-lilac text-equinesync-graphite font-medium px-4 py-2.5 text-[13px] tracking-wide hover:bg-equinesync-lilac/90 disabled:opacity-60"
          >
            {submitting ? "Signing in…" : mfa ? "Verify code" : "Sign in to Admin Portal"}
          </button>
        </form>

        <div className="mt-6 text-center text-[11.5px] tracking-wide text-equinesync-frost/45">
          Not a platform admin?{" "}
          <a
            href="/login"
            data-testid="admin-login-customer-link"
            className="text-equinesync-lilac hover:text-equinesync-frost"
          >
            Customer sign-in →
          </a>
        </div>
      </div>
    </div>
  );
}
