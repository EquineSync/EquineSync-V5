import React, { useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

// FF-04-R008: a rider account with no recorded age is treated as a possible
// minor, so messages to it go to a guardian or are held. /auth/me sets
// needs_birthdate; the rider records their date of birth once here.
export default function RiderBirthdatePrompt() {
  const { user, refreshMe } = useAuth();
  const [birthdate, setBirthdate] = useState("");
  const [saving, setSaving] = useState(false);
  if (!user?.needs_birthdate || user?.birthdate_required) return null;   // the required step asks instead

  const submit = async (e) => {
    e.preventDefault();
    if (!birthdate) return;
    setSaving(true);
    try {
      const r = await api.post("/me/birthdate", { birthdate });
      toast.success(r.data?.minor_status === "adult"
        ? "Thanks. Your barn can now message you directly."
        : "Thanks. Messages for you will go through your parent or guardian.");
      if (refreshMe) await refreshMe();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "Could not save your date of birth");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mx-5 lg:mx-10 mt-4 mb-2">
      <form
        onSubmit={submit}
        className="bg-brand-slate border-l-4 border-brand-lilac p-4 flex flex-wrap items-end gap-3 text-equine-lavender text-sm tracking-wide rounded-r-md"
        data-testid="rider-birthdate-prompt"
      >
        <div className="flex-1 min-w-[220px]">
          <div className="font-medium text-white mb-0.5">Add your date of birth</div>
          <div className="text-equine-lavender text-[13px]">
            Your barn needs your age before it can message you directly. Riders under 18 are reached through a parent or guardian.
          </div>
        </div>
        <label className="sr-only" htmlFor="rider-birthdate">Date of birth</label>
        <input
          id="rider-birthdate"
          type="date"
          value={birthdate}
          onChange={(e) => setBirthdate(e.target.value)}
          required
          data-testid="rider-birthdate-input"
          className="bg-equine-soft border border-equine-graphite/60 rounded-xl px-3 py-2 text-equine-ivory focus:outline-none focus:border-equine-lilac"
        />
        <button type="submit" disabled={saving || !birthdate} data-testid="rider-birthdate-save" className="btn-primary disabled:opacity-60">
          {saving ? "Saving…" : "Save"}
        </button>
      </form>
    </div>
  );
}
