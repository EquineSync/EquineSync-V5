import React, { useCallback, useEffect, useRef, useState } from "react";
import { Outlet, Navigate, useLocation } from "react-router-dom";
import { useAuth } from "../../context/AuthContext";
import { BirthdateGate } from "../../components/BirthdateRequiredStep";
import TermsGate from "../../components/TermsGate";
import { api } from "../../lib/api";
import { isPlatformAdmin } from "../../lib/permissions";
import AdminSidebar from "./AdminSidebar";
import AdminTopbar from "./AdminTopbar";
import AdminForbidden from "./AdminForbidden";
import StepUpDialog from "./StepUpDialog";
import { SIGN_IN_AGAIN_CODES, privilegedSessionCode, signInAgainText } from "../../lib/privilegedSession";
import MfaCard from "../../components/MfaCard";
import PageBoundary from "../../components/PageBoundary";
import SupportSessionBanner, { SupportSubjectContext } from "./SupportSessionBanner";

/**
 * Admin-1 — outer shell for the /admin/* namespace.
 *
 * Gating rules (must match backend require_platform_role):
 *   - Unauthenticated → kick to /login with a redirect-back hint.
 *   - Authenticated but no platform_role → render AdminForbidden (NOT
 *     a generic 404; the user should know exactly why they were blocked
 *     so they don't poke at the route trying to break in).
 *   - Authenticated with platform_role ∈ PLATFORM_ROLES → render the
 *     shell + nested route via <Outlet/>.
 *
 * The shell intentionally does not mount any data layer here — section
 * pages call their own endpoints. This keeps the layout cheap and
 * forces every section to declare its own loading/empty/error states.
 *
 * The one exception (P01-E, decision D-08): the shell polls
 * /admin/portal/health for the audit store's recent failure history and shows
 * it as what it is (Codex N-420-01): a process-local observation with a time,
 * not a switch. Each fail-closed operation checks its own audit write when it
 * runs; a failed health read is an unknown, not an audit failure.
 *
 * FF-42-R004: the same poll carries when this privileged session ends (`session`, from the server's row), which
 * the support banner shows on every admin page with an End Session button.
 */
const AUDIT_HEALTH_POLL_MS = 60000;

// P01-D (D-03): the server refuses a privileged request without an ok privileged
// session and names why in the X-Privileged-Session header. The shell reads
// the header off every refused response (an interceptor installed while the
// shell is mounted) and shows the one thing the person can do about it: enrol
// the second factor, confirm a code (step-up), or sign in again. It never
// retries the refused request.
export { PRIVILEGED_SESSION_HEADER } from "../../lib/privilegedSession";
export const PRIVILEGED_SESSION_EVENT = "equine:privileged-session";

function usePrivilegedSessionSignal() {
  const [code, setCode] = useState(null);
  useEffect(() => {
    const response = api?.interceptors?.response;
    const id = response?.use ? response.use(
      (r) => r,
      (error) => {
        const value = privilegedSessionCode(error);
        if (value && typeof window !== "undefined") {
          window.dispatchEvent(new CustomEvent(PRIVILEGED_SESSION_EVENT, { detail: { code: value } }));
        }
        return Promise.reject(error);
      },
    ) : null;
    const onSignal = (e) => setCode(e?.detail?.code || null);
    window.addEventListener(PRIVILEGED_SESSION_EVENT, onSignal);
    return () => {
      if (id !== null && response?.eject) response.eject(id);
      window.removeEventListener(PRIVILEGED_SESSION_EVENT, onSignal);
    };
  }, []);
  return [code, setCode];
}

// R-465-05: "Sign in again" is a real re-authentication. It ends this sign-in
// through the ordinary logout lifecycle (the server revokes the refresh token
// and the privileged session; the shell's dirty-work protection still
// applies), so the login page shows its credential form instead of bouncing
// the same refused session back here. The layout's unauthenticated branch
// then sends the person to the login page with the path to return to.
function SignInAgainButton({ onSignInAgain, busy, error, testId, children }) {
  return (
    <>
      <button type="button" onClick={onSignInAgain} disabled={busy} data-testid={testId}
              className="mt-6 inline-block rounded-full bg-equinesync-slate px-5 py-2.5 text-[13px] text-equinesync-frost disabled:opacity-60">
        {busy ? "Ending this sign-in…" : children}
      </button>
      {error && <div role="alert" data-testid={`${testId}-error`} className="mt-3 text-[13px] font-medium text-equinesync-graphite">{error}</div>}
    </>
  );
}

export function SessionEndedNotice({ code, onSignInAgain, busy, error }) {
  return (
    <div role="alert" data-testid="admin-session-ended" data-code={code}
         className="min-h-screen flex items-center justify-center bg-equinesync-frost text-equinesync-graphite px-6">
      <div className="max-w-md text-center">
        <h1 className="font-display text-2xl">Sign in again to continue</h1>
        <p className="mt-3 text-[14px] text-equinesync-graphite/75">
          {signInAgainText(code, "This sign-in cannot use the admin portal.")} Admin access needs a sign-in that
          completed your authenticator code and is within 30 minutes of its last activity and 12 hours of sign-in.
          Your ordinary account access is unaffected until you sign in again; signing in again ends this sign-in
          and asks for your password and a code.
        </p>
        <SignInAgainButton onSignInAgain={onSignInAgain} busy={busy} error={error} testId="admin-session-ended-signin">
          Sign in again
        </SignInAgainButton>
      </div>
    </div>
  );
}

export function EnrolmentRequired({ user, onSignInAgain, busy, error }) {
  return (
    <div data-testid="admin-enrolment-required" className="min-h-screen bg-equinesync-frost text-equinesync-graphite px-6 py-12">
      <div className="max-w-xl mx-auto">
        <h1 className="font-display text-2xl">Set up your authenticator app to use the admin portal</h1>
        <p className="mt-3 text-[14px] text-equinesync-graphite/75">
          {user?.email ? <span className="text-equinesync-slate">{user.email}</span> : "This account"} holds a platform role.
          Platform access needs a second factor on every sign-in: enrol an authenticator app below, keep the recovery
          codes in the vault, then sign in again with a code. A remembered device never substitutes for it here.
        </p>
        <div className="mt-6"><MfaCard platformRole /></div>
        <SignInAgainButton onSignInAgain={onSignInAgain} busy={busy} error={error} testId="admin-enrolment-signin">
          Sign in again with a code
        </SignInAgainButton>
      </div>
    </div>
  );
}

// Ends this sign-in through AuthContext.logout; returns the handler plus its
// busy / error state. A refused logout (the dirty-work guard said no, or the
// request failed) keeps the notice up with the reason.
function useReauthenticate(logout) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const signInAgain = useCallback(async () => {
    if (busy) return;
    setBusy(true); setError(null);
    try {
      const ended = await logout();
      if (ended === false) setError("This sign-in could not be ended yet. Finish or save what you were doing, then try again.");
    } catch (err) {
      setError(err?.message || "This sign-in could not be ended.");
    } finally {
      setBusy(false);
    }
  }, [busy, logout]);
  return { signInAgain, busy, error };
}

function useAuditHealth(enabled) {
  const [health, setHealth] = useState({ audit: null, session: null, checking: false, ended: false, observedAt: null, readFailedAt: null });
  const readNow = useRef(null);
  useEffect(() => {
    if (!enabled) return undefined;
    let alive = true;
    const read = async () => {
      try {
        const r = await api.get("/admin/portal/health");
        if (alive) setHealth({ audit: r?.data?.audit || null, session: r?.data?.session || null, checking: false, ended: false,
                               observedAt: new Date().toISOString(), readFailedAt: null });
      } catch (err) {
        // Not an audit failure: the health read itself failed. Keep the last
        // observation and say that it is stale. A 403 is the server refusing
        // this sign-in's privileged session (FF-42-R004): the session has ended,
        // so its end time is not shown again.
        const refused = err?.response?.status === 403;
        if (alive) setHealth((h) => ({ ...h, readFailedAt: new Date().toISOString(), ended: h.ended || refused,
                                       session: refused ? null : h.session, checking: refused ? false : h.checking }));
      }
    };
    readNow.current = read;
    read();
    const t = setInterval(read, AUDIT_HEALTH_POLL_MS);
    return () => { alive = false; readNow.current = null; clearInterval(t); };
  }, [enabled]);
  // FF-42-R004: when the server's end time comes, ask the server again instead of leaving a past time up. Activity
  // may have moved the time on; the answer shows the new time, or the refusal ends the session.
  const expiresAt = health.session?.expires_at || null;
  useEffect(() => {
    if (!expiresAt) return undefined;
    const due = () => {
      setHealth((h) => (h.session?.expires_at === expiresAt ? { ...h, checking: true } : h));
      if (readNow.current) readNow.current();
    };
    const wait = Date.parse(expiresAt) - Date.now();
    if (!(wait > 0)) { due(); return undefined; }
    const t = setTimeout(due, Math.min(wait, 2147483647));
    return () => clearTimeout(t);
  }, [expiresAt]);
  return health;
}

const clock = (iso) => (iso ? new Date(iso).toLocaleTimeString() : "");

export function AuditDegradedBanner({ audit, observedAt = null, readFailedAt = null }) {
  // No observation yet and the read failed: say so; claim nothing about the store.
  if (!audit && readFailedAt) {
    return (
      <div role="status" data-testid="admin-audit-health-unknown"
           className="border-b border-equinesync-graphite/15 bg-equinesync-frost px-6 py-2 text-[12.5px] text-equinesync-graphite/80">
        Audit health unknown: the health read failed at {clock(readFailedAt)}. This says nothing about the audit
        store itself; each fail-closed operation checks its own audit write when it runs.
      </div>
    );
  }
  if (!audit) return null;
  const stale = readFailedAt
    ? ` Last observed ${clock(observedAt)}; the health read has failed since ${clock(readFailedAt)}.`
    : "";
  if (!audit.degraded) {
    if (!readFailedAt) return null;
    return (
      <div role="status" data-testid="admin-audit-health-stale"
           className="border-b border-equinesync-graphite/15 bg-equinesync-frost px-6 py-2 text-[12.5px] text-equinesync-graphite/80">
        Audit health stale: no recent audit failures were observed in this API process as of {clock(observedAt)}, but the
        health read has failed since {clock(readFailedAt)}.
      </div>
    );
  }
  const n = audit.failures_in_window ?? "?";
  const mins = Math.round((audit.window_seconds || 600) / 60);
  return (
    <div
      role="alert"
      data-testid="admin-audit-degraded"
      className="border-b border-equinesync-slate bg-equinesync-slate text-equinesync-frost px-6 py-2 text-[12.5px]"
    >
      <span className="font-medium">Audit failures observed:</span> in this API process,{" "}
      <span data-testid="admin-audit-degraded-count">{n}</span> audit write{n === 1 ? "" : "s"} failed in the last {mins} min
      {audit.last_failure_at ? ` (last at ${clock(audit.last_failure_at)})` : ""}
      {observedAt ? `, observed ${clock(observedAt)}` : ""}.
      Each fail-closed operation (Assist reads; money, messaging and critical actions) still checks its own audit write
      when it runs and is refused only if that write fails; routine reads may have unrecorded audit rows.
      {stale}
      {readFailedAt ? <span data-testid="admin-audit-stale" /> : null}
    </div>
  );
}

// IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): a platform account with no date of birth gives it before
// the portal opens, as every signed-in surface does (components/BirthdateRequiredStep.jsx). #1587 PR 5b: so does the
// Terms agreement while it holds the account (components/TermsGate.jsx).
export default function AdminLayout() {
  return <BirthdateGate><TermsGate><AdminPortalLayout /></TermsGate></BirthdateGate>;
}

function AdminPortalLayout() {
  const { user, loading, logout } = useAuth();
  const location = useLocation();
  const [signal, setSignal] = usePrivilegedSessionSignal();
  const reauth = useReauthenticate(logout);
  // The sign-in's own state, as /auth/me reported it, decides before any request is made.
  const initial = user?.privileged_session && user.privileged_session.ok === false ? user.privileged_session.code : null;
  const code = signal || initial;
  const health = useAuditHealth(Boolean(user) && isPlatformAdmin(user) && !code);
  const [subject, setSubject] = useState(null);

  if (loading) {
    return (
      <div
        className="min-h-screen flex items-center justify-center bg-equinesync-frost"
        data-testid="admin-layout-loading"
      >
        <div className="text-equinesync-graphite/75 text-sm tracking-wide">
          Loading admin portal…
        </div>
      </div>
    );
  }

  if (!user) {
    return (
      <Navigate
        to={`/admin/portal/login?redirect=${encodeURIComponent(location.pathname)}`}
        replace
      />
    );
  }

  if (!isPlatformAdmin(user)) {
    return <AdminForbidden user={user} />;
  }

  if (code === "enrolment_required") {
    return <EnrolmentRequired user={user} onSignInAgain={reauth.signInAgain} busy={reauth.busy} error={reauth.error} />;
  }
  if (code && SIGN_IN_AGAIN_CODES.has(code)) {
    return <SessionEndedNotice code={code} onSignInAgain={reauth.signInAgain} busy={reauth.busy} error={reauth.error} />;
  }

  return (
    <div
      className="min-h-screen flex bg-equinesync-frost text-equinesync-graphite"
      data-testid="admin-layout-shell"
    >
      {code === "step_up_required" && <StepUpDialog onClose={() => setSignal(null)} />}
      <AdminSidebar user={user} />
      <div className="flex-1 flex flex-col min-w-0">
        <AdminTopbar user={user} />
        <SupportSessionBanner pathname={location.pathname} session={health.session} readFailedAt={health.readFailedAt}
                              checking={health.checking} ended={health.ended}
                              subject={subject} onEndSession={reauth.signInAgain} busy={reauth.busy} error={reauth.error} />
        <AuditDegradedBanner audit={health.audit} observedAt={health.observedAt} readFailedAt={health.readFailedAt} />
        <main className="flex-1 overflow-y-auto p-6 md:p-8" data-testid="admin-content">
          <SupportSubjectContext.Provider value={setSubject}>
            <PageBoundary><Outlet /></PageBoundary>
          </SupportSubjectContext.Provider>
        </main>
      </div>
    </div>
  );
}
