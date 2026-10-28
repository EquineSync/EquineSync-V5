// FF-29-R009 (founder answer QR-029): how routine owner updates reach this
// owner by email. Dormant: renders nothing while the server answers 404.
import React, { useEffect, useRef, useState } from "react";
import { Mail } from "lucide-react";
import { api } from "../lib/api";
import { Card } from "./Primitives";

const LABELS = {
  daily: ["One daily email", "Updates published since your last digest arrive together once a day."],
  each: ["An email for each update", "Each new update is emailed when it is published, from now on. Earlier updates are not resent."],
  off: ["No routine emails", "Updates stay in the app. Invoices, messages and urgent alerts are not affected."],
};

export default function OwnerUpdateEmailCard({ className = "" }) {
  const [view, setView] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    api.get("/notifications/owner-update-email").then(r => { if (live.current) setView(r.data); })
      .catch(err => { if (live.current) setView(err?.response?.status === 404 ? false : { loadError: true }); });
    return () => { live.current = false; };
  }, []);
  if (!view) return null;
  if (view.loadError) return <Card className={`mt-6 ${className}`}><p role="alert">Your update email choice could not be loaded. Try again later.</p></Card>;
  const choose = async cadence => {
    if (busy || cadence === view.cadence) return;
    setBusy(true); setError(null);
    try { const r = await api.put("/notifications/owner-update-email", { cadence }); if (live.current) setView(r.data); }
    catch { if (live.current) setError("Your choice was not saved."); }
    finally { if (live.current) setBusy(false); }
  };
  return (
    <Card className={`mt-6 ${className}`} data-testid="owner-update-email-card">
      <div className="label-eyebrow">Your notifications</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><Mail className="w-5 h-5 text-equine-lilac" /> Emails about routine updates</h3>
      <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">Updates about your horses are always in the app as soon as they are published. Choose how routine updates also reach you by email.</p>
      <fieldset className="mt-4 space-y-2" disabled={busy}>
        <legend className="sr-only">Emails about routine updates</legend>
        {(view.options || ["daily", "each", "off"]).map(option => (
          <label key={option} className="flex items-start gap-2 text-[13.5px] text-equine-ivory">
            <input type="radio" name="owner-update-email" checked={view.cadence === option} onChange={() => choose(option)} className="mt-1" />
            <span><span className="block">{LABELS[option]?.[0] || option}</span><span className="block text-[12.5px] text-equine-silver/70">{option === "daily" && view.daily_digest_available === false ? "The daily email is not ready yet; until it is, this sends no routine email." : LABELS[option]?.[1]}</span></span>
          </label>
        ))}
      </fieldset>
      {error && <p role="alert" className="text-[13px] mt-2">{error}</p>}
    </Card>
  );
}
