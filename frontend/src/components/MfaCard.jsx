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
import React, { useCallback, useEffect, useState } from "react";
import { KeyRound } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";
export const PRIVILEGED_SESSION_HEADER = "x-privileged-session";
const SIGN_IN_AGAIN_TEXT = {
  enrolment_required: "This account must enrol before it can replace or turn off a factor.",
  expired_idle: "Your admin session expired after 30 minutes without activity.",
  expired_absolute: "Your admin session reached its 12-hour limit.",
  revoked: "Your admin session has ended.",
  mfa_not_proven: "This sign-in did not complete the second factor.",
  no_session: "This sign-in has no admin session.",
  no_verdict: "This sign-in has no admin session.",
};

export function privilegedSessionCode(err) {
  const headers = err?.response?.headers || {};
  const value = headers[PRIVILEGED_SESSION_HEADER] || headers[PRIVILEGED_SESSION_HEADER.toUpperCase()];
  return value ? String(value) : null;
}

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
  // { action: "replace" | "disable", code } while the server wants a fresh code first.
  const [stepUp, setStepUp] = useState(null);
  const [ended, setEnded] = useState(null);
  const load = useCallback(() => api.get("/auth/mfa").then((r) => setStatus(r.data)).catch(() => setStatus(null)), []);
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
    catch (err) { if (!refused(err, "replace")) toast.error(err?.response?.data?.detail || "Could not start"); }
    finally { setBusy(false); }
  };
  const confirm = async (e) => {
    e.preventDefault(); setBusy(true);
    try {
      const r = await api.post("/auth/mfa/confirm", { code: code.trim() });
      setRecovery(r.data.recovery_codes || []); setSignInAgain(Boolean(r.data.sign_in_again)); setEnrol(null); setCode("");
      toast.success(enrol?.replacing ? "Authenticator replaced; the old one and the old recovery codes no longer work" : "Second factor on");
      load();
    } catch (err) { if (!refused(err, "replace")) toast.error(err?.response?.data?.detail || "That code did not match"); }
    finally { setBusy(false); }
  };
  const disable = async (e) => {
    e.preventDefault(); setBusy(true);
    try { await api.post("/auth/mfa/disable", { code: code.trim() }); toast.success("Second factor off; other sessions ended"); setDisabling(false); setCode(""); load(); }
    catch (err) { if (!refused(err, "disable")) toast.error(err?.response?.data?.detail || "That code did not match"); }
    finally { setBusy(false); }
  };
  // One code confirms the step-up for this session, then the action is repeated.
  const confirmStepUp = async (e) => {
    e.preventDefault(); if (!stepUp?.code.trim() || busy) return;
    setBusy(true);
    try {
      await api.post("/auth/mfa/step-up", { code: stepUp.code.trim() });
      const action = stepUp.action; setStepUp(null); setBusy(false);
      if (action === "replace") await start("replace");
      else { setDisabling(true); setCode(""); }
    } catch (err) {
      const sessionCode = privilegedSessionCode(err);
      if (sessionCode) { setStepUp(null); setEnded(sessionCode); }
      else toast.error(err?.response?.data?.detail || "That code did not match");
      setBusy(false);
    }
  };

  return (
    <Card className={className} data-testid="mfa-card">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <div className="label-eyebrow">Sign-in</div>
          <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><KeyRound className="w-5 h-5 text-equine-lilac" /> Second factor</h3>
          <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl" data-testid="mfa-policy-copy">
            A code from an authenticator app (any that speaks TOTP) when you sign in, with eight one-time recovery codes for a lost phone.{" "}
            {platform
              ? "This account holds a platform role: the code is asked on every sign-in, a remembered device never substitutes for it, and replacing or turning off the factor needs a code confirmed within the last ten minutes."
              : "A device you choose to remember skips the code for 30 days."}
          </p>
        </div>
        <StatusPill tone={status.enabled ? "success" : "neutral"} data-testid="mfa-status">{status.enabled ? `on · ${status.recovery_codes_left} recovery codes left` : "off"}</StatusPill>
      </div>
      {ended && (
        <div role="alert" data-testid="mfa-session-ended" data-code={ended} className="mt-4 rounded-lg border border-equine-amber/40 bg-equine-amber/5 p-3 text-[13px] text-equine-ivory">
          {SIGN_IN_AGAIN_TEXT[ended] || "This sign-in cannot change the second factor."} Sign in again with your password and a code, then come back here.
        </div>
      )}
      {recovery && (
        <div className="mt-4 rounded-lg border border-equine-amber/40 bg-equine-amber/5 p-3" data-testid="mfa-recovery-codes">
          <div className="text-[13px] text-equine-ivory mb-1">Keep these recovery codes somewhere safe. Each works once and they are not shown again.</div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-1 font-mono text-[13px] text-equine-ivory">{recovery.map((c) => <div key={c}>{c}</div>)}</div>
          {signInAgain && <div className="mt-2 text-[13px] text-equine-ivory" data-testid="mfa-sign-in-again">To use the admin portal, sign in again with a code from the new app.</div>}
          <button type="button" onClick={() => setRecovery(null)} className="text-[12px] underline mt-2">I have saved them</button>
        </div>
      )}
      {stepUp && (
        <form onSubmit={confirmStepUp} className="mt-4 space-y-3" data-testid="mfa-step-up-form">
          <div className="text-[13px] text-equine-ivory">
            {stepUp.action === "replace" ? "Replacing the authenticator" : "Turning the second factor off"} needs a code confirmed within the last ten minutes on this sign-in. Enter the current code from your app, or a recovery code.
          </div>
          <input value={stepUp.code} onChange={(e) => setStepUp({ ...stepUp, code: e.target.value })} inputMode="numeric" autoComplete="one-time-code"
                 placeholder="Current code or a recovery code" data-testid="mfa-step-up-code" className={input} />
          <div className="flex flex-wrap gap-2">
            <button type="submit" disabled={!stepUp.code.trim() || busy} data-testid="mfa-step-up-confirm" className="btn-primary disabled:opacity-40">Confirm code</button>
            <button type="button" onClick={() => setStepUp(null)} className="btn-secondary">Not now</button>
          </div>
        </form>
      )}
      {!status.enabled && !enrol && <button type="button" onClick={() => start("enrol")} disabled={busy} data-testid="mfa-enrol" className="btn-primary mt-4 disabled:opacity-50">Turn on</button>}
      {enrol && (
        <form onSubmit={confirm} className="mt-4 space-y-3" data-testid="mfa-enrol-form" data-replacing={enrol.replacing ? "true" : "false"}>
          <div className="text-[13px] text-equine-ivory">
            {enrol.replacing ? "Scan this with the NEW authenticator app, then enter the code it shows. The old app and the old recovery codes keep working until you confirm." : "Scan this with your authenticator app, then enter the code it shows."}
          </div>
          {enrol.qr_svg ? (
            <div className="inline-block rounded-lg bg-white p-2" data-testid="mfa-qr">
              <img alt="QR code for your authenticator app" width={184} height={184}
                src={`data:image/svg+xml;base64,${btoa(unescape(encodeURIComponent(enrol.qr_svg)))}`} />
            </div>
          ) : null}
          <div className="text-[12px] text-equine-silver/70">Can't scan? Type this key into the app instead.</div>
          <div className="font-mono text-[14px] tracking-wider text-equine-ivory break-all" data-testid="mfa-secret">{enrol.secret}</div>
          <a href={enrol.otpauth_uri} className="text-[12px] text-equine-lilac underline break-all">Open in an authenticator app on this device</a>
          <input value={code} onChange={(e) => setCode(e.target.value)} inputMode="numeric" placeholder="6-digit code" data-testid="mfa-confirm-code" className={input} />
          <div className="flex flex-wrap gap-2"><button type="submit" disabled={code.trim().length < 6 || busy} data-testid="mfa-confirm" className="btn-primary disabled:opacity-40">{enrol.replacing ? "Confirm and replace" : "Confirm and turn on"}</button><button type="button" onClick={() => setEnrol(null)} className="btn-secondary">Cancel</button></div>
        </form>
      )}
      {status.enabled && !enrol && !disabling && !stepUp && (
        <div className="flex flex-wrap gap-2 mt-4">
          <button type="button" onClick={() => start("replace")} disabled={busy} data-testid="mfa-replace" className="btn-primary disabled:opacity-50">Replace authenticator</button>
          <button type="button" onClick={() => { setDisabling(true); setCode(""); setEnded(null); }} data-testid="mfa-disable" className="btn-secondary">Turn off</button>
        </div>
      )}
      {status.enabled && disabling && (
        <form onSubmit={disable} className="mt-4 space-y-3" data-testid="mfa-disable-form">
          <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="Current code or a recovery code" data-testid="mfa-disable-code" className={input} />
          <div className="flex flex-wrap gap-2"><button type="submit" disabled={!code.trim() || busy} data-testid="mfa-disable-confirm" className="btn-primary disabled:opacity-40">Turn off and end other sessions</button><button type="button" onClick={() => setDisabling(false)} className="btn-secondary">Keep it on</button></div>
        </form>
      )}
    </Card>
  );
}
