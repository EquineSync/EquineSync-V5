import React, { useEffect, useState } from "react";
import brandHorse from "../assets/brand/icon_horse_frost.png";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, tokens, fmtDate } from "../lib/api";
import AccountAgreements, { presentedAgreements, uncheckedAgreements } from "../components/AccountAgreements";
import { Logo } from "../components/Logo";
import { useAuth } from "../context/AuthContext";
import { SETUP_ROUTE } from "../lib/roleLanding";
import { toast } from "sonner";
import { ShieldCheck, AlertTriangle } from "lucide-react";
import { BRAND_FOOTLINE } from "../lib/landingContent";

export default function AcceptInvite() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const token = params.get("token");
  const [invite, setInvite] = useState(null);
  const [error, setError] = useState("");
  const [fullName, setFullName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [birthdate, setBirthdate] = useState("");
  const [needsRiderBirthdate, setNeedsRiderBirthdate] = useState(false);
  const [requestMessage, setRequestMessage] = useState("");
  const [agreementActor, setAgreementActor] = useState(null);
  const [agreements, setAgreements] = useState(uncheckedAgreements);
  const [submitting, setSubmitting] = useState(false);
  const { setSession } = useAuth();

  useEffect(() => {
    if (!token) { setError("Missing invitation token"); return; }
    api.get(`/invites/verify?token=${encodeURIComponent(token)}`)
      .then((r) => { setInvite(r.data); setFullName(r.data.full_name || ""); })
      .catch((e) => setError(e?.response?.data?.detail || "This invitation link is no longer valid."));
  }, [token]);

  const isRider = invite?.role === "rider";
  // IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): every new account gives a date of birth.
  const asksBirthdate = isRider || invite?.birthdate_required === true || needsRiderBirthdate;

  const submit = async (e) => {
    e.preventDefault();
    if (password.length < 8) return toast.error("Password must be at least 8 characters");
    if (password !== confirm) return toast.error("Passwords don't match");
    setSubmitting(true);
    setRequestMessage("");
    try {
      // FF-04-R008: a rider invitation records the rider's date of birth.
      const body = { token, password, full_name: fullName, ...(asksBirthdate && birthdate ? { birthdate } : {}) };
      if (!agreementActor) {
        const { data } = await api.post("/invites/accept", { ...body, agreement_preview: true });
        if (!["self", "guardian"].includes(data?.agreement_actor)) {
          setRequestMessage("Could not check this invitation. Try again.");
          return;
        }
        setAgreementActor(data.agreement_actor);
        return;
      }
      const r = await api.post("/invites/accept", {
        ...body, ...(agreementActor === "self" ? presentedAgreements(agreements) : {}),
      });
      tokens.set({ token: r.data.token, refresh_token: r.data.refresh_token });
      if (setSession) setSession(r.data.user);
      toast.success("Welcome to the barn");
      if (r.data.auto_launch_onboarding) {
        navigate(SETUP_ROUTE, { replace: true });
      } else {
        navigate("/", { replace: true });
      }
    } catch (e) {
      const detail = e?.response?.data?.detail;
      if (detail?.code === "legal_versions_changed") {
        setAgreements(uncheckedAgreements);
        setRequestMessage(detail.message);
        return;
      }
      if (detail?.code === "invite_birthdate_required") {
        setNeedsRiderBirthdate(true);
        setAgreementActor(null);
        setAgreements(uncheckedAgreements);
      }
      if (detail?.code === "guardian_invitation_agreement_required") {
        setAgreementActor("guardian");
        setAgreements(uncheckedAgreements);
        setRequestMessage(detail.message);
        return;
      }
      toast.error(detail?.message || (typeof detail === "string" ? detail : "") || "Could not accept invitation");
    } finally { setSubmitting(false); }
  };

  return (
    <div className="min-h-screen w-full grid lg:grid-cols-2 bg-equine-black" data-testid="accept-invite-page">
      <div className="relative hidden lg:block bg-equine-navy">
        <img
          src={brandHorse}
          alt=""
          aria-hidden="true"
          className="absolute inset-0 m-auto w-2/3 max-w-md object-contain opacity-20"
        />
        <div className="absolute inset-0 bg-gradient-to-br from-equine-navy via-equine-navy/85 to-equine-navyDeep" />
        <div className="relative z-10 h-full flex flex-col justify-between p-12 text-white">
          <Logo onNavy />
          <div className="max-w-md">
            <div className="text-[10.5px] tracking-[0.28em] uppercase text-equine-icyLight font-semibold mb-5">You've been invited</div>
            <h2 className="font-display text-5xl xl:text-6xl leading-[1.05] text-white">
              A seat at the barn awaits.
            </h2>
            <p className="mt-6 text-equine-lavender text-[15px] leading-relaxed">
              Set your password to join the team. A short guided setup follows so you can get started.
            </p>
          </div>
          <div className="text-[11px] tracking-[0.22em] uppercase text-equine-lavender">© <span className="normal-case">EquineSync</span> · {BRAND_FOOTLINE}</div>
        </div>
      </div>

      <div className="flex items-center justify-center px-6 py-12">
        <div className="w-full max-w-md">
          <div className="lg:hidden mb-10"><Logo /></div>
          {error && (
            <div className="equine-card p-8 text-center" data-testid="invite-error">
              <AlertTriangle className="mx-auto text-equine-clay mb-3" />
              <h2 className="font-display text-2xl text-equine-ivory mb-2">Invitation unavailable</h2>
              <p className="text-equine-inkMuted text-[14px]">{error}</p>
              <button onClick={() => navigate("/login")} className="btn-secondary mt-6">Go to sign in</button>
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
                <fieldset disabled={submitting || Boolean(agreementActor)} className="space-y-5">
                  <div>
                    <label className="label-eyebrow block mb-2">Email</label>
                    <div className="text-[14px] text-equine-silver bg-equine-soft border border-equine-graphite/60 rounded-xl px-4 py-3">{invite.email}</div>
                  </div>
                  <div>
                    <label className="label-eyebrow block mb-2">Full name</label>
                    <input value={fullName} onChange={(e) => setFullName(e.target.value)} required data-testid="accept-name"
                      className="w-full bg-equine-soft border border-equine-graphite/60 rounded-xl px-4 py-3 text-equine-ivory focus:outline-none focus:border-equine-lilac" />
                  </div>
                  {asksBirthdate && (
                    <div>
                      <label className="label-eyebrow block mb-2">Date of birth</label>
                      <input type="date" value={birthdate} onChange={(e) => setBirthdate(e.target.value)} required data-testid="accept-birthdate"
                        className="w-full bg-equine-soft border border-equine-graphite/60 rounded-xl px-4 py-3 text-equine-ivory focus:outline-none focus:border-equine-lilac" />
                      <div className="mt-1 text-[11px] text-equine-inkMuted" data-testid="accept-birthdate-hint">
                        {invite?.birthdate_required ? "Every account gives a date of birth. Anyone under 18 joins through a parent or guardian." : "Riders under 18 join through a parent or guardian."}
                      </div>
                    </div>
                  )}
                  <div>
                    <label className="label-eyebrow block mb-2">New password</label>
                    <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={8} data-testid="accept-password"
                      className="w-full bg-equine-soft border border-equine-graphite/60 rounded-xl px-4 py-3 text-equine-ivory focus:outline-none focus:border-equine-lilac" />
                  </div>
                  <div>
                    <label className="label-eyebrow block mb-2">Confirm password</label>
                    <input type="password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required minLength={8} data-testid="accept-confirm"
                      className="w-full bg-equine-soft border border-equine-graphite/60 rounded-xl px-4 py-3 text-equine-ivory focus:outline-none focus:border-equine-lilac" />
                  </div>
                </fieldset>
                {agreementActor && <button type="button" className="btn-secondary" onClick={() => {
                  setAgreementActor(null);
                  setAgreements(uncheckedAgreements);
                  setRequestMessage("");
                }}>Change details</button>}
                {agreementActor === "guardian" && !requestMessage &&
                  <p>This invitation needs an authorized guardian’s agreement. Request a review below or check for an existing approval. Contact the barn if you need help.</p>}
                {requestMessage && <p role="status">{requestMessage}</p>}
                {agreementActor === "self" && <AccountAgreements prefix="invite" values={agreements}
                  onChange={(field, value) => setAgreements(previous => ({ ...previous, [field]: value }))} />}
                <button disabled={submitting || (agreementActor === "self" && (!agreements.accept_terms || !agreements.accept_privacy))} data-testid="accept-submit" className="btn-primary w-full disabled:opacity-60 inline-flex items-center justify-center gap-2">
                  <ShieldCheck className="w-4 h-4" /> {submitting ? "Checking…" : !agreementActor ? "Continue"
                    : agreementActor === "guardian" ? "Request or check guardian review" : "Accept & enter the barn"}
                </button>
                <div className="text-[11px] text-equine-inkMuted text-center">This invitation expires on {fmtDate(invite.expires_at)}.</div>
              </form>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
