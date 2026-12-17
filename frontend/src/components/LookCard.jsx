// "Colors": the person's own look for the app (founder, 17 Dec 2026). The look changes when the server has kept it and
// /auth/me answers with it, so the menu, the logo and the page change together and a failed save changes nothing.
import React, { useEffect, useRef, useState } from "react";
import { Palette } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { LOOKS, lookFor } from "../lib/looks";
import { Card } from "./Primitives";

export default function LookCard({ className = "" }) {
  const { user, refreshMe } = useAuth();
  const [saving, setSaving] = useState(null);
  const [notice, setNotice] = useState(null);
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  const current = lookFor(user);

  const choose = async (look) => {
    if (saving || look.id === current) return;
    setSaving(look.id); setNotice(null);
    try {
      await api.put("/account/look", { look: look.id });
      const me = await refreshMe();
      if (live.current) setNotice({ text: me?.app_look === look.id ? `Your colors are now ${look.name}.` : "Saved. Your new colors show the next time you open EquineSync." });
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (live.current) setNotice({ failed: true, text: typeof detail === "string" ? detail : "Your colors were not saved. Try again." });
    } finally {
      if (live.current) setSaving(null);
    }
  };

  return (
    <Card className={className} data-testid="look-card">
      <h2 className="font-display text-2xl text-equine-ivory flex items-center gap-2"><Palette aria-hidden="true" className="w-5 h-5 text-equine-deepIce" /> Colors</h2>
      <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">Choose how EquineSync looks for you, on every device you sign in on. Nobody else's colors change.</p>
      <fieldset className="mt-4">
        <legend className="sr-only">Your colors</legend>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          {LOOKS.map((look) => {
            const checked = look.id === (saving || current);
            return (
              <label key={look.id} data-testid={`look-${look.id}`}
                className={`flex items-center gap-3 rounded-xl border-2 bg-white p-3 min-h-[44px] cursor-pointer focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-equine-navy ${checked ? "border-equine-chosen" : "border-equine-hairline hover:border-equine-graphite"}`}>
                <input type="radio" name="app-look" value={look.id} checked={checked} aria-disabled={Boolean(saving)}
                  onChange={() => choose(look)} className="w-4 h-4 shrink-0 accent-equine-chosen" />
                <span className="min-w-0 flex-1">
                  <span className="block text-[15px] font-medium text-equine-ink">{look.name}</span>
                  <span className="block text-sm text-equine-inkMuted">{look.about}</span>
                </span>
                <span aria-hidden="true" className={`look-swatch look-swatch-${look.id}`} />
              </label>
            );
          })}
        </div>
      </fieldset>
      <p role={notice?.failed ? "alert" : "status"} className={`text-sm mt-3 ${notice?.failed ? "text-equine-clay" : "text-equine-ink"}`}>{saving ? "Saving…" : notice?.text}</p>
    </Card>
  );
}
