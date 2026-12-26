import React, { useEffect, useRef, useState } from "react";
import { useSearchParams, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { AccountCard, AccountShell } from "../components/AccountShell";
import { BUTTON_PRIMARY } from "../lib/siteButtons";
import { CheckCircle2, AlertTriangle, MailCheck, Loader2 } from "lucide-react";
import { recentLinkSentence, tooManyMessage } from "../lib/tooManyRequests";

export default function VerifyEmail() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const token = params.get("token");
  const [status, setStatus] = useState("verifying"); // verifying | success | error
  const [error, setError] = useState("");
  const [resendEmail, setResendEmail] = useState("");
  const [resent, setResent] = useState(false);
  const [resendLinkNote, setResendLinkNote] = useState("");
  const [resendLoading, setResendLoading] = useState(false);
  const [resendError, setResendError] = useState("");
  const resending = useRef(false);
  const ran = useRef(false); // guard against React 18 StrictMode double-invoke

  useEffect(() => {
    if (ran.current) return;
    ran.current = true;
    if (!token) {
      setStatus("error");
      setError("This verification link is missing its token.");
      return;
    }
    api.post("/auth/verify-email", { token })
      .then(() => setStatus("success"))
      .catch((err) => {
        setStatus("error");
        setError(err?.response?.data?.detail || "This verification link is invalid or has expired.");
      });
  }, [token]);

  const resend = async (e) => {
    e.preventDefault();
    if (resending.current) return;
    resending.current = true;
    setResendError("");
    setResendLoading(true);
    try {
      const sent = await api.post("/auth/resend-verification", { email: resendEmail });
      setResendLinkNote(recentLinkSentence(sent?.data, "verification"));
      setResent(true);
    } catch (err) {
      setResendError(tooManyMessage(err, null) || "We couldn't confirm your verification request. Please try again.");
    } finally {
      resending.current = false;
      setResendLoading(false);
    }
  };

  return (
    <AccountShell testId="verify-email-page">
      <main className="flex-1 flex items-center justify-center px-6 pt-4 pb-16">
        <AccountCard className="w-full max-w-md p-8 sm:p-10 text-center">
          {status === "verifying" && (
            <div data-testid="verify-loading">
              <Loader2 className="mx-auto mb-4 animate-spin text-equine-ink" size={36} />
              <h1 className="es-page-title text-equine-ink mb-2">Confirming your email…</h1>
              <p className="text-[15px] text-equine-inkMuted">One moment while we verify your link.</p>
            </div>
          )}

          {status === "success" && (
            <div data-testid="verify-success">
              <CheckCircle2 className="mx-auto mb-4 text-equine-ink" size={40} />
              <h1 className="es-page-title text-equine-ink mb-3">Email Confirmed</h1>
              <p className="text-[15px] mb-8 text-equine-inkMuted">
                Thank you — your email address is now verified. You're all set.
              </p>
              <button
                onClick={() => navigate("/login")}
                data-testid="verify-goto-login"
                className={`${BUTTON_PRIMARY} w-full py-3 text-[15px] disabled:opacity-60`}
              >
                Continue to Sign In
              </button>
            </div>
          )}

          {status === "error" && (
            <div data-testid="verify-error">
              <AlertTriangle className="mx-auto mb-4 text-equine-clay" size={38} />
              <h1 className="es-page-title text-equine-ink mb-3">Link Unavailable</h1>
              <p className="text-[15px] mb-7 text-equine-inkMuted">{error}</p>

              {resent ? (
                <div className="flex items-center justify-center gap-2 text-[15px] text-equine-ink" data-testid="verify-resent">
                  <MailCheck size={16} /> Request accepted. If an account exists and is unverified, check your inbox for verification instructions.{resendLinkNote}
                </div>
              ) : (
                <form onSubmit={resend} className="space-y-3 text-left" data-testid="verify-resend-form">
                  <label className="label-eyebrow block">
                    Resend verification email
                  </label>
                  <input
                    type="email" value={resendEmail} onChange={(e) => setResendEmail(e.target.value)}
                    disabled={resendLoading}
                    required placeholder="you@your-domain.com" data-testid="verify-resend-email"
                    className="input-field"
                  />
                  {resendError && <p role="alert" className="text-[15px] text-equine-clay">{resendError}</p>}
                  <button
                    type="submit" disabled={resendLoading} data-testid="verify-resend-submit"
                    className={`${BUTTON_PRIMARY} w-full py-3 text-[15px] disabled:opacity-60`}
                  >
                    {resendLoading ? "Sending…" : "Send a New Link"}
                  </button>
                </form>
              )}

              <button
                onClick={() => navigate("/login")}
                data-testid="verify-back-login"
                className="mt-6 w-full text-center text-[15px] text-equine-ink hover:underline underline-offset-4"
              >
                Back to Sign In
              </button>
            </div>
          )}
        </AccountCard>
      </main>
    </AccountShell>
  );
}
