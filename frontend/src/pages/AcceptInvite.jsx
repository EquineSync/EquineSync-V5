import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, tokens, fmtDate } from "../lib/api";
import { AccountPanel } from "../components/AccountShell";
import { Logo } from "../components/Logo";
import { BUTTON_OUTLINE, BUTTON_PRIMARY } from "../lib/siteButtons";
import { PasswordInput } from "../components/PasswordInput";
import { useAuth } from "../context/AuthContext";
import { SETUP_ROUTE } from "../lib/roleLanding";
import { toast } from "sonner";
import { ShieldCheck, AlertTriangle } from "lucide-react";

export default function AcceptInvite() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const token = params.get("token");
  const [invite, setInvite] = useState(null);
  const [error, setError] = useState("");
  // FF-04-R001: a link that was valid once (revoked, accepted, expired) tells the invitee how to go on.
  const [askAgain, setAskAgain] = useState(false);
  const [fullName, setFullName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [birthdate, setBirthdate] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const { setSession } = useAuth();
  // FF-04-R001: each opening of a link on this page is numbered, and ends (before the next is painted) when the link
  // changes or the page is left, so an answer that comes back for an earlier opening (even of the same link) is that
  // opening's, and is ignored.
  const opening = useRef(0);
  useLayoutEffect(() => {   // each link starts clean, before it is painted
    setInvite(null); setError(""); setAskAgain(false);
    setSubmitting(false); setPassword(""); setConfirm(""); setBirthdate("");
    return () => { opening.current += 1; };
  }, [token]);

  useEffect(() => {
    // FF-04-R001: a late answer for a link no longer open here is ignored.
    let current = true;
    if (!token) { setError("Missing invitation token"); return undefined; }
    api.get(`/invites/verify?token=${encodeURIComponent(token)}`)
      .then((r) => { if (current) { setInvite(r.data); setFullName(r.data.full_name || ""); } })
      .catch((e) => {
        if (!current) return;
        setAskAgain(e?.response?.status === 410);
        setError(e?.response?.data?.detail || "This invitation link is no longer valid.");
      });
    return () => { current = false; };
  }, [token]);

  const isRider = invite?.role === "rider";
  // IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): every new account gives a date of birth.
  const asksBirthdate = isRider || invite?.birthdate_required === true;

  const submit = async (e) => {
    e.preventDefault();
    if (password.length < 8) return toast.error("Password must be at least 8 characters");
    if (password !== confirm) return toast.error("Passwords don't match");
    setSubmitting(true);
    const submittedIn = opening.current;
    try {
      // FF-04-R008: a rider invitation records the rider's date of birth.
      const body = { token, password, full_name: fullName, ...(asksBirthdate && birthdate ? { birthdate } : {}) };
      const r = await api.post("/invites/accept", body);
      if (opening.current !== submittedIn) return;   // FF-04-R001: accepted for an earlier opening; this page moved on
      tokens.set({ token: r.data.token, refresh_token: r.data.refresh_token });
      if (setSession) setSession(r.data.user);
      toast.success("Welcome to the barn");
      if (r.data.auto_launch_onboarding) {
        navigate(SETUP_ROUTE, { replace: true });
      } else {
        navigate("/", { replace: true });
      }
    } catch (e) {
      // FF-04-R001: a link was opened here since this was sent: the answer was that earlier opening's.
      if (opening.current !== submittedIn) return;
      // Revoked (or claimed by another attempt) while the form was open: the form gives way to the answer.
      if (e?.response?.data?.detail?.code === "invitation_no_longer_valid") { setError(e.response.data.detail.message); return; }

      const detail = e?.response?.data?.detail;
      toast.error(detail?.message || (typeof detail === "string" ? detail : "") || "Could not accept invitation");
    } finally { if (opening.current === submittedIn) setSubmitting(false); }
  };

  return (
    <div className="es-light min-h-screen w-full grid lg:grid-cols-2 bg-equine-black" data-testid="accept-invite-page">
      <AccountPanel eyebrow="You've been invited" title="A seat at the barn awaits.">
        Set your password to join the team. A short guided setup follows so you can get started.
      </AccountPanel>

      <div className="flex items-center justify-center px-6 py-12">
        <div className="w-full max-w-md">
          <div className="lg:hidden mb-10 [&_.es-tagline]:whitespace-nowrap"><Logo /></div>
          {error && (
            <div className="equine-card p-8 text-center" data-testid="invite-error">
              <AlertTriangle className="mx-auto text-equine-clay mb-3" />
              <h2 className="font-display text-2xl text-equine-ivory mb-2">Invitation unavailable</h2>
              <p className="text-equine-inkMuted text-[14px]">{error}</p>
              {askAgain && (
                <p className="mt-3 text-equine-inkMuted text-[14px]" data-testid="invite-ask-again">
                  If you've already joined, sign in. If not, ask the person who invited you to send a new invitation.
                </p>
              )}
              <button onClick={() => navigate("/login")} className={`${BUTTON_OUTLINE} mt-5 min-h-[44px] px-5 text-[15px]`}>Go to sign in</button>
            </div>
          )}

          {!error && !invite && <div className="text-equine-inkMuted">Verifying your invitation…</div>}

          {!error && invite && (
            <>
              <div className="label-eyebrow mb-4">Welcome to {invite.barn?.name || <span className="normal-case">EquineSync</span>}</div>
              <h1 className="font-display text-4xl text-equine-ivory leading-none">Set your password</h1>
              <p className="mt-3 text-equine-inkMuted">
                You've been invited as <span className="text-equine-ink capitalize">{invite.role.replace('_', ' ')}</span> by <span className="text-equine-ivory">{invite.invited_by_name}</span>.
              </p>

              <form onSubmit={submit} className="mt-8 space-y-5" data-testid="accept-form">
                <div>
                  <label className="label-eyebrow block mb-2">Email</label>
                  <div className="text-[14px] text-equine-silver bg-equine-soft border border-equine-graphite/60 rounded-xl px-4 py-3">{invite.email}</div>
                </div>
                <div>
                  <label className="label-eyebrow block mb-2">Full name</label>
                  <input value={fullName} onChange={(e) => setFullName(e.target.value)} required data-testid="accept-name"
                    className="input-field" />
                </div>
                {asksBirthdate && (
                  <div>
                    <label className="label-eyebrow block mb-2">Date of birth</label>
                    <input type="date" value={birthdate} onChange={(e) => setBirthdate(e.target.value)} required data-testid="accept-birthdate"
                      className="input-field" />
                    <div className="mt-1 text-[14px] text-equine-inkMuted" data-testid="accept-birthdate-hint">
                      {invite?.birthdate_required ? "Every account gives a date of birth. Anyone under 18 joins through a parent or guardian." : "Riders under 18 join through a parent or guardian."}
                    </div>
                  </div>
                )}
                <div>
                  <label htmlFor="accept-password" className="label-eyebrow block mb-2">New password</label>
                  <PasswordInput key={token} id="accept-password" name="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={8} data-testid="accept-password"
                    className="input-field" />
                </div>
                <div>
                  <label htmlFor="accept-confirm" className="label-eyebrow block mb-2">Confirm password</label>
                  <PasswordInput key={token} id="accept-confirm" name="confirmed password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required minLength={8} data-testid="accept-confirm"
                    className="input-field" />
                </div>
                <button disabled={submitting} data-testid="accept-submit" className={`${BUTTON_PRIMARY} w-full min-h-[48px] text-[15px] disabled:opacity-60`}>
                  <ShieldCheck className="w-4 h-4" /> {submitting ? "Setting up…" : "Accept & enter the barn"}
                </button>
                <div className="text-[14px] text-equine-inkMuted text-center">This invitation expires on {fmtDate(invite.expires_at)}.</div>
              </form>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
