// G1 WS-E (ES-FEAT-IDENTITY-004): a second factor with any authenticator app.
// Enrol, scan or type the secret, confirm one code, keep the recovery codes.
import React, { useCallback, useEffect, useState } from "react";
import { KeyRound } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";

export default function MfaCard({ className = "" }) {
  const [status, setStatus] = useState(null);
  const [enrol, setEnrol] = useState(null);
  const [code, setCode] = useState("");
  const [recovery, setRecovery] = useState(null);
  const [disabling, setDisabling] = useState(false);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api.get("/auth/mfa").then((r) => setStatus(r.data)).catch(() => setStatus(null)), []);
  useEffect(() => { load(); }, [load]);
  if (!status) return null;

  const start = async () => { setBusy(true); try { const r = await api.post("/auth/mfa/enroll"); setEnrol(r.data); setCode(""); } catch (err) { toast.error(err?.response?.data?.detail || "Could not start"); } finally { setBusy(false); } };
  const confirm = async (e) => {
    e.preventDefault(); setBusy(true);
    try { const r = await api.post("/auth/mfa/confirm", { code: code.trim() }); setRecovery(r.data.recovery_codes || []); setEnrol(null); setCode(""); toast.success("Second factor on"); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "That code did not match"); }
    finally { setBusy(false); }
  };
  const disable = async (e) => {
    e.preventDefault(); setBusy(true);
    try { await api.post("/auth/mfa/disable", { code: code.trim() }); toast.success("Second factor off; other sessions ended"); setDisabling(false); setCode(""); load(); }
    catch (err) { toast.error(err?.response?.data?.detail || "That code did not match"); }
    finally { setBusy(false); }
  };

  return (
    <Card className={className} data-testid="mfa-card">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <div className="label-eyebrow">Sign-in</div>
          <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><KeyRound className="w-5 h-5 text-equine-lilac" /> Second factor</h3>
          <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">A code from an authenticator app (any that speaks TOTP) when you sign in on a new device, with eight one-time recovery codes for a lost phone. A device you choose to remember skips the code for 30 days.</p>
        </div>
        <StatusPill tone={status.enabled ? "success" : "neutral"} data-testid="mfa-status">{status.enabled ? `on · ${status.recovery_codes_left} recovery codes left` : "off"}</StatusPill>
      </div>
      {recovery && (
        <div className="mt-4 rounded-lg border border-equine-amber/40 bg-equine-amber/5 p-3" data-testid="mfa-recovery-codes">
          <div className="text-[13px] text-equine-ivory mb-1">Keep these recovery codes somewhere safe. Each works once and they are not shown again.</div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-1 font-mono text-[13px] text-equine-ivory">{recovery.map((c) => <div key={c}>{c}</div>)}</div>
          <button type="button" onClick={() => setRecovery(null)} className="text-[12px] underline mt-2">I have saved them</button>
        </div>
      )}
      {!status.enabled && !enrol && <button type="button" onClick={start} disabled={busy} data-testid="mfa-enrol" className="btn-primary mt-4 disabled:opacity-50">Turn on</button>}
      {enrol && (
        <form onSubmit={confirm} className="mt-4 space-y-3" data-testid="mfa-enrol-form">
          <div className="text-[13px] text-equine-ivory">Scan this with your authenticator app, then enter the code it shows.</div>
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
          <div className="flex flex-wrap gap-2"><button type="submit" disabled={code.trim().length < 6 || busy} data-testid="mfa-confirm" className="btn-primary disabled:opacity-40">Confirm and turn on</button><button type="button" onClick={() => setEnrol(null)} className="btn-secondary">Cancel</button></div>
        </form>
      )}
      {status.enabled && !disabling && <button type="button" onClick={() => { setDisabling(true); setCode(""); }} data-testid="mfa-disable" className="btn-secondary mt-4">Turn off</button>}
      {status.enabled && disabling && (
        <form onSubmit={disable} className="mt-4 space-y-3" data-testid="mfa-disable-form">
          <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="Current code or a recovery code" data-testid="mfa-disable-code" className={input} />
          <div className="flex flex-wrap gap-2"><button type="submit" disabled={!code.trim() || busy} data-testid="mfa-disable-confirm" className="btn-primary disabled:opacity-40">Turn off and end other sessions</button><button type="button" onClick={() => setDisabling(false)} className="btn-secondary">Keep it on</button></div>
        </form>
      )}
    </Card>
  );
}
