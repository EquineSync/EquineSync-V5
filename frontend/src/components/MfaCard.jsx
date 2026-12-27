// G1 WS-E (ES-FEAT-IDENTITY-004): a second factor with any authenticator app.
// Enrol, scan or type the secret, confirm one code, keep the recovery codes.
// P01-D (D-03 (5), Codex R-465-08): an enrolled account can also REPLACE its
// authenticator here (a lost or new phone): the server keeps the old factor
// until the new one is confirmed, then issues eight new recovery codes. For a
// platform-role account the server protects replacement and turning off with
// a privileged session and a step-up (a code within the last ten minutes);
// when it answers `step_up_required` the card asks for one code, confirms it
// through /auth/mfa/step-up and repeats the action. When it answers that the
// sign-in itself cannot do this (expired, revoked, unproven) the card says so
// and asks the person to sign in again.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { KeyRound } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { privilegedSessionCode, signInAgainText } from "../lib/privilegedSession";
import { NOT_SENT_OFFLINE, sentOffline, useOnline } from "../lib/onlineRequired";
import OnlineRequiredNote from "./OnlineRequiredNote";

// What to tell the person when a request failed. A wrong code is only ever a
// 401 / 422 with the server's own words; no response at all, or a server
// error, must never be reported as "did not match" (the code may already have
// been spent on the server side).
export function failureText(err, wrongCodeFallback) {
  // FF-03-R008: a press that left with no connection was never sent, so no code was spent.
  if (sentOffline(err)) return NOT_SENT_OFFLINE;
  if (!err?.response) return "Could not reach the server. If you entered a recovery code it may already have been used; check the recovery-code count before trying another.";
  const status = err.response.status;
  const detail = err.response.data?.detail;
  if (status >= 500) return "The server could not complete this; try again in a moment.";
  if (typeof detail === "string" && detail) return detail;
  return wrongCodeFallback;
}

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ink placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none text-[15px] min-h-[44px]";

// `platformRole`: the account holds a platform role (the caller knows it from the
// signed-in user); the copy and the step-up prompt are worded for that policy.
export default function MfaCard({ className = "", platformRole = false }) {
  const [status, setStatus] = useState(null);
  const [enrol, setEnrol] = useState(null);
  const [code, setCode] = useState("");
  const [recovery, setRecovery] = useState(null);
  const [signInAgain, setSignInAgain] = useState(false);
  const [disabling, setDisabling] = useState(false);
  const [busy, setBusy] = useState(false);
  // { action: "replace" | "confirm" | "disable", code } while the server wants a fresh code first.
  // "confirm" keeps the secret already scanned: the pending confirm is resubmitted, never restarted.
  const [stepUp, setStepUp] = useState(null);
  const [ended, setEnded] = useState(null);
  // Codex R-465-M03: a step-up in flight owns a continuation (the action it
  // was asked for). Cancelling the step-up, abandoning the enrolment or
  // leaving the card advances this counter, and a step-up that then succeeds
  // dispatches nothing: a cancelled flow never sends a later sensitive request.
  const stepUpRun = useRef(0);
  const cancelContinuation = () => { stepUpRun.current += 1; };
  useEffect(() => () => { stepUpRun.current += 1; }, []);
  // FF-03-R008: every action here needs a connection, so each is turned off, with the reason, while there is none.
  const online = useOnline();
  // The first load decides whether the card renders at all; a later reload that
  // fails keeps what is on screen (the recovery codes shown once must not vanish).
  const load = useCallback(() => api.get("/auth/mfa").then((r) => setStatus(r.data)).catch(() => {
    setStatus((current) => { if (current) toast.error("Could not refresh the second-factor status"); return current; });
  }), []);
  useEffect(() => { load(); }, [load]);
  if (!status) return null;
  const platform = Boolean(platformRole);

  // The server's refusal codes: a stale step-up asks for a code here; an
  // ended or unproven sign-in cannot continue from this card.
  const refused = (err, action) => {
    const sessionCode = privilegedSessionCode(err);
    if (sessionCode === "step_up_required") { setStepUp({ action, code: "" }); return true; }
    if (sessionCode) { setEnded(sessionCode); return true; }
    return false;
  };

  const start = async (action = "enrol") => {
    setBusy(true); setEnded(null);
    try { const r = await api.post("/auth/mfa/enroll"); setEnrol({ ...r.data, replacing: action === "replace" }); setCode(""); setStepUp(null); }
    catch (err) { if (!refused(err, "replace")) toast.error(failureText(err, "Could not start")); }
    finally { setBusy(false); }
  };
  const confirm = async (e, pendingCode = code, afterStepUp = false) => {
    if (e && e.preventDefault) e.preventDefault();
    setBusy(true);
    try {
      const r = await api.post("/auth/mfa/confirm", { code: pendingCode.trim() });
      setRecovery(r.data.recovery_codes || []); setSignInAgain(Boolean(r.data.sign_in_again)); setEnrol(null); setCode("");
      toast.success(enrol?.replacing ? "Authenticator replaced; the old one, the old recovery codes and every other sign-in no longer work" : "Second factor on");
      load();
    } catch (err) {
      if (refused(err, "confirm")) return;
      // A code typed before a step-up has usually expired by the time it is resubmitted (a code lasts about a minute).
      if (afterStepUp && err?.response?.status === 422) toast.error("The step-up took longer than a code lasts; enter the current code from the NEW app.");
      else toast.error(failureText(err, "That code did not match"));
    }
    finally { setBusy(false); }
  };
  const disable = async (e) => {
    e.preventDefault(); setBusy(true);
    try { await api.post("/auth/mfa/disable", { code: code.trim() }); toast.success("Second factor off; other sessions ended"); setDisabling(false); setCode(""); load(); }
    catch (err) { if (!refused(err, "disable")) toast.error(failureText(err, "That code did not match")); }
    finally { setBusy(false); }
  };
  // One code confirms the step-up for this session, then the action is repeated.
  const confirmStepUp = async (e) => {
    e.preventDefault(); if (!stepUp?.code.trim() || busy) return;
    setBusy(true);
    const run = ++stepUpRun.current;
    try {
      await api.post("/auth/mfa/step-up", { code: stepUp.code.trim() });
      if (run !== stepUpRun.current) {
        // Cancelled while the server was answering: the step-up stands for this
        // sign-in, the action it was for is not performed.
        setBusy(false); toast.error("The code was confirmed, but the action was cancelled in the meantime; start it again if you still want it.");
        return;
      }
      const action = stepUp.action; setStepUp(null); setBusy(false);
      if (action === "replace") await start("replace");
      else if (action === "confirm") await confirm(null, code, true);
      else { setDisabling(true); setCode(""); }
    } catch (err) {
      const sessionCode = privilegedSessionCode(err);
      if (sessionCode) { setStepUp(null); setEnded(sessionCode); }
      else toast.error(failureText(err, "That code did not match"));
      setBusy(false);
    }
  };

  return (
    <Card className={className} data-testid="mfa-card">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <div className="label-eyebrow">Sign-In</div>
          <h3 className="font-display text-2xl text-equine-ink mt-1 flex items-center gap-2"><KeyRound className="w-5 h-5 text-equine-lilac" /> Second Factor</h3>
          <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl" data-testid="mfa-policy-copy">
            A code from an authenticator app (any that speaks TOTP) when you sign in, with eight one-time recovery codes for a lost phone.{" "}
            {platform
              ? "This account holds a platform role: the code is asked on every sign-in, a remembered device never substitutes for it, and replacing or turning off the factor needs a code confirmed within the last ten minutes."
              : "A device you choose to remember skips the code for 30 days."}
          </p>
        </div>
        <StatusPill tone={status.enabled ? "success" : "neutral"} data-testid="mfa-status">{status.enabled ? `on · ${status.recovery_codes_left} recovery codes left` : "off"}</StatusPill>
      </div>
      {ended && (
        <div role="alert" data-testid="mfa-session-ended" data-code={ended} className="mt-4 rounded-lg border border-equine-amber/40 bg-equine-amber/5 p-3 text-sm text-equine-ink">
          {signInAgainText(ended, "This sign-in cannot change the second factor.")} Sign in again with your password and a code, then come back here.
        </div>
      )}
      {recovery && (
        <div className="mt-4 rounded-lg border border-equine-amber/40 bg-equine-amber/5 p-3" data-testid="mfa-recovery-codes">
          <div className="text-sm text-equine-ink mb-1">Keep these recovery codes somewhere safe. Each works once and they are not shown again.</div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-1 font-mono text-sm text-equine-ink">{recovery.map((c) => <div key={c}>{c}</div>)}</div>
          {signInAgain && <div className="mt-2 text-sm text-equine-ink" data-testid="mfa-sign-in-again">To use the admin portal, sign in again with a code from the new app.</div>}
          <button type="button" onClick={() => setRecovery(null)} className="text-sm underline mt-2">I Have Saved Them</button>
        </div>
      )}
      {stepUp && (
        <form onSubmit={confirmStepUp} className="mt-4 space-y-3" data-testid="mfa-step-up-form">
          <div className="text-sm text-equine-ink">
            {stepUp.action === "disable" ? "Turning the second factor off" : "Replacing the authenticator"} needs a code confirmed within the last ten minutes on this sign-in. Enter the current code from your {stepUp.action === "confirm" ? "OLD" : ""} app, or a recovery code{stepUp.action === "confirm" ? "; the new app you just scanned is kept" : ""}.
          </div>
          <input value={stepUp.code} onChange={(e) => setStepUp({ ...stepUp, code: e.target.value })} inputMode="numeric" autoComplete="one-time-code"
                 placeholder="Current code or a recovery code" data-testid="mfa-step-up-code" className={input} />
          <div className="flex flex-wrap gap-2">
            <button type="submit" disabled={!stepUp.code.trim() || busy || !online} data-testid="mfa-step-up-confirm" className="btn-primary disabled:opacity-40">Confirm Code</button>
            <button type="button" onClick={() => { cancelContinuation(); setStepUp(null); }} data-testid="mfa-step-up-cancel" className="btn-secondary">Not Now</button>
          </div>
        </form>
      )}
      {!status.enabled && !enrol && <button type="button" onClick={() => start("enrol")} disabled={busy || !online} data-testid="mfa-enrol" className="btn-primary mt-4 disabled:opacity-50">Turn On</button>}
      {enrol && !stepUp && (
        <form onSubmit={confirm} className="mt-4 space-y-3" data-testid="mfa-enrol-form" data-replacing={enrol.replacing ? "true" : "false"}>
          <div className="text-sm text-equine-ink">
            {enrol.replacing ? "Scan this with the NEW authenticator app, then enter the code it shows. The old app and the old recovery codes keep working until you confirm." : "Scan this with your authenticator app, then enter the code it shows."}
          </div>
          {enrol.qr_svg ? (
            <div className="inline-block rounded-lg bg-white p-2" data-testid="mfa-qr">
              <img alt="QR code for your authenticator app" width={184} height={184}
                src={`data:image/svg+xml;base64,${btoa(unescape(encodeURIComponent(enrol.qr_svg)))}`} />
            </div>
          ) : null}
          <div className="text-sm text-equine-inkMuted">Can't scan? Type this key into the app instead.</div>
          <div className="font-mono text-[15px] tracking-wider text-equine-ink break-all" data-testid="mfa-secret">{enrol.secret}</div>
          <a href={enrol.otpauth_uri} className="text-sm text-equine-ink underline break-all">Open in an Authenticator App on This Device</a>
          <input value={code} onChange={(e) => setCode(e.target.value)} inputMode="numeric" placeholder="6-digit code" data-testid="mfa-confirm-code" className={input} />
          <div className="flex flex-wrap gap-2"><button type="submit" disabled={code.trim().length < 6 || busy || !online} data-testid="mfa-confirm" className="btn-primary disabled:opacity-40">{enrol.replacing ? "Confirm and Replace" : "Confirm and Turn On"}</button><button type="button" onClick={() => { cancelContinuation(); setEnrol(null); setCode(""); }} data-testid="mfa-enrol-cancel" className="btn-secondary">Cancel</button></div>
        </form>
      )}
      {status.enabled && !enrol && !disabling && !stepUp && (
        <div className="flex flex-wrap gap-2 mt-4">
          <button type="button" onClick={() => start("replace")} disabled={busy || !online} data-testid="mfa-replace" className="btn-primary disabled:opacity-50">Replace Authenticator</button>
          <button type="button" onClick={() => { setDisabling(true); setCode(""); setEnded(null); }} disabled={!online} data-testid="mfa-disable" className="btn-secondary disabled:opacity-50">Turn Off</button>
        </div>
      )}
      {status.enabled && disabling && (
        <form onSubmit={disable} className="mt-4 space-y-3" data-testid="mfa-disable-form">
          <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="Current code or a recovery code" data-testid="mfa-disable-code" className={input} />
          <div className="flex flex-wrap gap-2"><button type="submit" disabled={!code.trim() || busy || !online} data-testid="mfa-disable-confirm" className="btn-primary disabled:opacity-40">Turn Off and End Other Sessions</button><button type="button" onClick={() => setDisabling(false)} className="btn-secondary">Keep It On</button></div>
        </form>
      )}
      {!online && <OnlineRequiredNote testId="mfa-online-required" className="mt-4" />}
    </Card>
  );
}
