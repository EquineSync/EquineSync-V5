// P01-D (D-03 (4)): a sensitive action needs the second factor re-verified
// within the last ten minutes on this session. The server refused with the
// X-Privileged-Session: step_up_required header; this dialog takes one code,
// confirms it through POST /auth/mfa/step-up (bound to this user and session)
// and tells the person to repeat the action. It never retries the action
// itself: the person decides what to resubmit. Escape and the backdrop are "Not now": the code is not kept.
import React, { useRef, useState } from "react";
import { ShieldCheck } from "lucide-react";
import { api } from "../../lib/api";
import AdminDialog, { AdminDialogTitle } from "./AdminDialog";

export default function StepUpDialog({ onClose, onVerified, requestConfig }) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [verified, setVerified] = useState(null);
  const codeBox = useRef(null);

  const submit = async (e) => {
    e.preventDefault();
    if (!code.trim() || busy) return;
    setBusy(true); setError(null);
    try {
      const proof = { code: code.trim() };
      const { data } = requestConfig ? await api.post("/auth/mfa/step-up", proof, requestConfig) : await api.post("/auth/mfa/step-up", proof);
      setVerified(data);
      setCode("");
      if (onVerified) onVerified(data);
    } catch (err) {
      const status = err?.response?.status;
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : (status === 401 ? "That code did not match" : "Verification failed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <AdminDialog panelTestId="admin-step-up" onClose={onClose}
      className="fixed inset-0 z-50 flex items-center justify-center px-4"
      backdropClassName="absolute inset-0 bg-equinesync-dark/60"
      panelClassName="relative w-full max-w-md rounded-2xl bg-equinesync-frost p-6 text-equinesync-graphite shadow-xl"
      initialFocus={() => codeBox.current}>
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-full bg-equinesync-darkLift flex items-center justify-center" aria-hidden="true">
            <ShieldCheck className="w-5 h-5 text-equinesync-lilac" strokeWidth={1.6} />
          </div>
          <AdminDialogTitle className="font-display text-xl">Confirm your authenticator code</AdminDialogTitle>
        </div>
        {verified ? (
          <div className="mt-4 text-[14px]" data-testid="admin-step-up-verified" role="status">
            Verified. Sensitive actions are allowed on this session until {new Date(verified.valid_until).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" })}.
            Repeat the action you were doing.
            {verified.recovery_code_used && <div className="mt-2 text-equinesync-graphite/70">A recovery code was used; it is now spent.</div>}
          </div>
        ) : (
          <form onSubmit={submit} className="mt-4 space-y-3" data-testid="admin-step-up-form">
            <p className="text-[14px] text-equinesync-graphite/80">
              This action is sensitive. Enter the current code from your authenticator app, or a recovery code; the
              verification is good for ten minutes on this session only.
            </p>
            <input
              ref={codeBox}
              inputMode="numeric"
              autoComplete="one-time-code"
              aria-label="Authenticator code"
              data-testid="admin-step-up-code"
              className="w-full rounded-lg border border-equinesync-graphite/20 bg-equine-surface px-3 py-2.5 text-[15px] tracking-widest outline-none focus:border-equinesync-slate"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="123456"
            />
            {error && <div role="alert" data-testid="admin-step-up-error" className="text-[14px] font-medium text-equinesync-graphite">{error}</div>}
            <div className="flex items-center justify-end gap-2 pt-1">
              <button type="button" onClick={onClose} data-testid="admin-step-up-cancel"
                      className="rounded-full px-4 py-2 text-[14px] text-equinesync-graphite/70 hover:text-equinesync-graphite">Not now</button>
              <button type="submit" disabled={!code.trim() || busy} data-testid="admin-step-up-submit"
                      className="rounded-full bg-equinesync-slate px-5 py-2 text-[14px] text-equinesync-onAction disabled:opacity-50">
                {busy ? "Verifying…" : "Verify"}
              </button>
            </div>
          </form>
        )}
        {verified && (
          <div className="mt-4 flex justify-end">
            <button type="button" onClick={onClose} data-testid="admin-step-up-done"
                    className="rounded-full bg-equinesync-slate px-5 py-2 text-[14px] text-equinesync-onAction">Done</button>
          </div>
        )}
    </AdminDialog>
  );
}
