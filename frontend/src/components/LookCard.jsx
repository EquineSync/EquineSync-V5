// "Colors": the person's own look for the app (founder, 17 Dec 2026). The look changes when the server has kept it and
// /auth/me answers with it, so the menu, the logo and the page change together and a failed save changes nothing.
import React, { useEffect, useRef, useState } from "react";
import { Palette } from "lucide-react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { useLook } from "../lib/looks";
import LookOptions from "./LookOptions";
import { Card } from "./Primitives";
import { SCREENS_AT_NIGHT_PATH } from "../pages/ScreensAtNight";

export default function LookCard({ className = "" }) {
  const { user, refreshMe } = useAuth();
  const [saving, setSaving] = useState(null);
  const [notice, setNotice] = useState(null);
  const live = useRef(true);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  const current = useLook(user);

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
      <LookOptions name="app-look" value={saving || current} busy={saving} onChoose={choose} className="mt-4" />
      <p role={notice?.failed ? "alert" : "status"} className={`text-sm mt-3 ${notice?.failed ? "text-equine-clay" : "text-equine-ink"}`}>{saving ? "Saving…" : notice?.text}</p>
      <p className="text-sm text-equine-inkMuted mt-3">Working at night? <Link to={SCREENS_AT_NIGHT_PATH} className="underline text-equine-ink">Dim your screen</Link> with your phone's own settings.</p>
    </Card>
  );
}
