import React, { useEffect, useRef, useState } from "react";
import { useSearchParams, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { AccountCard, AccountShell } from "../components/AccountShell";
import { BUTTON_PRIMARY } from "../lib/siteButtons";
import { PasswordInput } from "../components/PasswordInput";
import { ShieldCheck, AlertTriangle, CheckCircle2 } from "lucide-react";
import { tooManyMessage } from "../lib/tooManyRequests";

export default function ResetPassword() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const token = params.get("token");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [status, setStatus] = useState("form"); // form | success | error | unknown
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const dispatching = useRef(null);
  const currentToken = useRef(token);
  currentToken.current = token;
  useEffect(() => {
    dispatching.current = null;
    setSubmitting(false); setStatus("form"); setError("");
  }, [token]);

  const submit = async (e) => {
    e.preventDefault();
    if (dispatching.current?.token === token) return;
    setError("");
    if (!token) { setError("This reset link is missing its token."); return; }
    if (password.length < 8) { setError("Password must be at least 8 characters."); return; }
    if (password !== confirm) { setError("Passwords don't match."); return; }
    const attempt = { token };
    dispatching.current = attempt;
    const current = () => currentToken.current === token && dispatching.current === attempt;
    setSubmitting(true);
    try {
      const { data } = await api.post("/auth/reset-password", { token, new_password: password });
      if (!current()) return;
      if (data?.ok !== true) throw new Error("Reset result unconfirmed");
      setStatus("success");
    } catch (err) {
      if (!current()) return;
      const responseStatus = err?.response?.status;
      if (responseStatus === 400 || responseStatus === 422 || responseStatus === 429) {
        const detail = err?.response?.data?.detail;
        setError(responseStatus === 429 ? tooManyMessage(err, "Too many reset attempts. Wait a moment, then try again.")
          : typeof detail === "string" ? detail : "Review this reset link and password before continuing.");
        setStatus("error");
        setSubmitting(false);
        dispatching.current = null;
      } else {
        setError("The result could not be confirmed. Try signing in with your new password before requesting another reset link. Do not submit this reset again.");
        setStatus("unknown");
      }
    } finally {
      if (current()) setSubmitting(false);
    }
  };

  return (
    <AccountShell testId="reset-password-page">
      <main className="flex-1 flex items-center justify-center px-6 pt-4 pb-16">
        <AccountCard className="w-full max-w-md p-8 sm:p-10">
          {status === "success" ? (
            <div className="text-center" data-testid="reset-success">
              <CheckCircle2 className="mx-auto mb-4 text-equine-ink" size={40} />
              <h1 className="es-page-title text-equine-ink mb-3">Password Updated</h1>
              <p className="text-[15px] mb-8 text-equine-inkMuted">
                Your password has been changed and all existing sessions were signed out. You can now sign in with your new password.
              </p>
              <button
                onClick={() => navigate("/login")}
                data-testid="reset-goto-login"
                className={`${BUTTON_PRIMARY} w-full py-3 text-[15px] disabled:opacity-60`}
              >
                Go to Sign In
              </button>
            </div>
          ) : (
            <>
              <div className="label-eyebrow mb-3">Password Reset</div>
              <h1 className="es-page-title text-equine-ink mb-2">Set a New Password</h1>
              <p className="text-[15px] mb-7 text-equine-inkMuted">Choose a strong password for your EquineSync account.</p>

              <form onSubmit={submit} className="space-y-5" data-testid="reset-form">
                <div>
                  <label htmlFor="reset-password-input" className="label-eyebrow block mb-2">New password</label>
                  <PasswordInput
                    key={token} id="reset-password-input" autoComplete="new-password"
                    value={password} onChange={(e) => setPassword(e.target.value)}
                    required minLength={8} autoFocus data-testid="reset-password-input"
                    className="input-field"
                  />
                </div>
                <div>
                  <label htmlFor="reset-confirm-input" className="label-eyebrow block mb-2">Confirm password</label>
                  <PasswordInput
                    key={token} id="reset-confirm-input" name="confirmed password" autoComplete="new-password"
                    value={confirm} onChange={(e) => setConfirm(e.target.value)}
                    required minLength={8} data-testid="reset-confirm-input"
                    className="input-field"
                  />
                </div>

                {error && (
                  <div className="flex items-start gap-2 text-[15px] text-equine-clay" data-testid="reset-error">
                    <AlertTriangle size={16} className="mt-0.5 shrink-0" /> <span>{error}</span>
                  </div>
                )}

                <button
                  type="submit" disabled={submitting || status === "unknown"} data-testid="reset-submit"
                  className={`${BUTTON_PRIMARY} w-full py-3 text-[15px] disabled:opacity-60`}
                >
                  <ShieldCheck size={16} /> {submitting ? "Updating…" : "Update Password"}
                </button>
              </form>

              <button
                onClick={() => navigate("/login")}
                data-testid="reset-back-login"
                className="mt-6 w-full text-center text-[15px] text-equine-ink hover:underline underline-offset-4"
              >
                Back to Sign In
              </button>
            </>
          )}
        </AccountCard>
      </main>
    </AccountShell>
  );
}
