import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { ageInYears } from "../lib/signupBirthdate";

// IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): an account with no age on record gives its date of
// birth before anything else. /auth/me sets birthdate_required; BirthdateGate (in every signed-in route guard: the
// app shell, the standalone horse pages, setup and the admin portal) shows this step in place of the page until the
// date is saved. Its one way out is signing out (lead, 9 Nov). POST /me/birthdate records it once and never replaces a
// recorded age, so the step shows the age the date gives and asks before saving.
export default function BirthdateRequiredStep() {
  const { refreshMe, logout } = useAuth();
  const [birthdate, setBirthdate] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const heading = useRef(null);
  const question = useRef(null);
  useEffect(() => { heading.current?.focus(); }, []);
  useEffect(() => { if (confirming) question.current?.focus(); }, [confirming]);

  const age = ageInYears(birthdate);
  const ask = (event) => {
    event.preventDefault();
    if (!birthdate || saving) return;
    setError("");
    if (age === null) { setError("Enter a real date of birth."); return; }
    setConfirming(true);
  };
  const save = async () => {
    if (saving) return;
    setSaving(true);
    setError("");
    try {
      await api.post("/me/birthdate", { birthdate });
      if (refreshMe) await refreshMe();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setConfirming(false);
      setError(typeof detail === "string" ? detail : "Your date of birth could not be saved. Try again.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="max-w-lg mx-auto mt-6" data-testid="birthdate-required-step" aria-labelledby="birthdate-required-title">
      <h1 id="birthdate-required-title" ref={heading} tabIndex={-1} className="font-display text-3xl text-equine-ink">
        Add your date of birth
      </h1>
      <p className="text-equine-inkMuted text-[14px] mt-3">
        EquineSync asks every account for a date of birth. It decides how your barn can reach you: anyone under 18 is
        reached through a parent or guardian. It is saved once and can't be changed here, so check it before you save;
        if it is ever wrong, EquineSync support (support@equine-sync.com) can correct it.
      </p>
      {!confirming ? (
        <form onSubmit={ask} className="mt-6 space-y-4" noValidate>
          <div>
            <label htmlFor="birthdate-required-input" className="label-eyebrow block mb-2">Date of birth</label>
            <input
              id="birthdate-required-input"
              type="date"
              value={birthdate}
              onChange={(e) => setBirthdate(e.target.value)}
              required
              aria-describedby={error ? "birthdate-required-error" : undefined}
              data-testid="birthdate-required-input"
              className="input-field w-full"
            />
          </div>
          {error && <p id="birthdate-required-error" role="alert" className="text-[13px] text-equine-clay" data-testid="birthdate-required-error">{error}</p>}
          <div className="flex flex-wrap items-center gap-3">
            <button type="submit" disabled={!birthdate} className="btn-primary disabled:opacity-60" data-testid="birthdate-required-save">
              Continue
            </button>
            {/* The one way out (lead, 9 Nov 2026): nothing else here can be skipped. */}
            {logout && (
              <button type="button" onClick={() => logout()} className="btn-secondary" data-testid="birthdate-required-sign-out">
                Sign out
              </button>
            )}
          </div>
        </form>
      ) : (
        <div className="mt-6 space-y-4" data-testid="birthdate-required-confirm">
          <p ref={question} tabIndex={-1} className="text-equine-ink text-[15px]" data-testid="birthdate-required-age">
            That makes you {age} {age === 1 ? "year" : "years"} old. Is that right?
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <button type="button" onClick={save} disabled={saving} className="btn-primary disabled:opacity-60" data-testid="birthdate-required-confirm-save">
              {saving ? "Saving…" : "Yes, save it"}
            </button>
            <button type="button" onClick={() => setConfirming(false)} disabled={saving} className="btn-secondary" data-testid="birthdate-required-change">
              Change it
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

// Every signed-in route guard renders its page through this: the required step takes the page's place, on a plain
// page of its own, until the date is saved.
export function BirthdateGate({ children }) {
  const { user } = useAuth();
  if (!user?.birthdate_required) return children;
  return (
    <div className="min-h-screen bg-equine-black px-5 py-10" data-testid="birthdate-gate">
      <BirthdateRequiredStep />
    </div>
  );
}
