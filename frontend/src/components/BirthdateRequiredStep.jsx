import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

// IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): an account with no age on record gives its date of
// birth before anything else. /auth/me sets birthdate_required; this step takes the place of every page until the
// date is saved (it cannot be skipped). POST /me/birthdate records it once and never replaces a recorded age.
export default function BirthdateRequiredStep() {
  const { refreshMe, logout } = useAuth();
  const [birthdate, setBirthdate] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const heading = useRef(null);
  useEffect(() => { heading.current?.focus(); }, []);

  const submit = async (event) => {
    event.preventDefault();
    if (!birthdate || saving) return;
    setSaving(true);
    setError("");
    try {
      await api.post("/me/birthdate", { birthdate });
      if (refreshMe) await refreshMe();
    } catch (err) {
      const detail = err?.response?.data?.detail;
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
        reached through a parent or guardian.
      </p>
      <form onSubmit={submit} className="mt-6 space-y-4" noValidate>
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
          <button type="submit" disabled={!birthdate || saving} className="btn-primary disabled:opacity-60" data-testid="birthdate-required-save">
            {saving ? "Saving…" : "Continue"}
          </button>
          {/* The one way out (lead, 9 Nov 2026): nothing else here can be skipped. */}
          {logout && (
            <button type="button" onClick={() => logout()} disabled={saving} className="btn-secondary" data-testid="birthdate-required-sign-out">
              Sign out
            </button>
          )}
        </div>
      </form>
    </section>
  );
}
