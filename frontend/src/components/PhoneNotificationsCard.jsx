// Phone notifications PR 1 (COMMS_FEATURES=phone_notifications): which of the reader's notices reach their phone.
// GET /notifications/phone (backend/core/phone_notifications.py) answers 404 while the switch is off, so the card shows
// nothing until it has answered with the reader's choice. The safety, welfare and emergency events always reach the
// phone, at any hour, and have no control; each same-day change has its own switch, saved on its own
// (PUT /notifications/phone). A push shows only a short generic message on the lock screen; the details are in the app.
import React, { useEffect, useRef, useState } from "react";
import { Smartphone } from "lucide-react";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { Switch } from "./ui/switch";

const ROUTE = "/notifications/phone";

// The safety class, in the server's order (core/phone_notifications.SAFETY_EVENTS).
export const SAFETY_LABELS = {
  incident_escalated: "An incident is escalated",
  missed_care: "Care is missed",
  urgent_help: "Someone asks for help urgently",
  urgent_instruction_change: "Care instructions change urgently",
  utility_failure: "A utility fails, such as water, power, fire, a gate or fencing",
};
// core/phone_notifications.SAME_DAY_EVENTS.
export const SAME_DAY_LABELS = {
  missed_medication: "Missed medication",
  facility_closure: "A location closed or quarantined",
  visit_moved_later: "A visit moved later today",
};

const isChoice = (data) => Boolean(data && typeof data.same_day === "object" && data.same_day && Array.isArray(data.safety));

export default function PhoneNotificationsCard({ className = "" }) {
  const [view, setView] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(null);
  const live = useRef(true);

  useEffect(() => {
    live.current = true;
    api.get(ROUTE).then((r) => { if (live.current) setView(isChoice(r?.data) ? r.data : null); })
      .catch((err) => {
        if (!live.current) return;
        // Not offered (the switch is off) hides the card; any other failure says so.
        if (err?.response?.status === 404) setView(null);
        else setLoadError("Your phone notification choices could not be loaded. Try again later.");
      });
    return () => { live.current = false; };
  }, []);

  if (loadError) {
    return <Card className={`mt-6 ${className}`} data-testid="phone-notifications-card"><p role="alert" className="text-equine-ivory">{loadError}</p></Card>;
  }
  if (!view) return null;

  const save = async (event, on) => {
    if (busy) return;
    setBusy(event); setError(null);
    try {
      const r = await api.put(ROUTE, { same_day: { [event]: on } });
      if (live.current && isChoice(r?.data)) setView(r.data);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (live.current) setError(typeof detail === "string" ? detail : "Your choice was not saved. Try again.");
    } finally {
      if (live.current) setBusy(null);
    }
  };

  const safety = view.safety.filter((event) => SAFETY_LABELS[event]);
  const sameDay = Object.keys(SAME_DAY_LABELS).filter((event) => event in view.same_day);
  return (
    <Card className={`mt-6 ${className}`} data-testid="phone-notifications-card">
      <div className="label-eyebrow">Your notifications</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2">
        <Smartphone className="w-5 h-5 text-equine-lilac" aria-hidden="true" /> Phone notifications
      </h3>
      <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">
        Your phone shows only a short message, never what happened or who it is about. Open EquineSync to see the details.
      </p>
      <section className="mt-5" aria-labelledby="phone-safety-heading">
        <h4 id="phone-safety-heading" className="text-equine-ivory text-[15px] font-semibold">Safety, welfare and emergency</h4>
        <p className="text-sm text-equine-inkMuted mt-1">These reach your phone at any hour, even during quiet hours. They can&apos;t be turned off.</p>
        <ul className="mt-2 space-y-2" data-testid="phone-safety-list">
          {safety.map((event) => (
            <li key={event} className="flex flex-wrap items-center justify-between gap-2" data-testid={`phone-safety-${event}`}>
              <span className="text-[15px] text-equine-ivory">{SAFETY_LABELS[event]}</span>
              <StatusPill tone="info">Always on</StatusPill>
            </li>
          ))}
        </ul>
      </section>
      <section className="mt-5" aria-labelledby="phone-same-day-heading">
        <h4 id="phone-same-day-heading" className="text-equine-ivory text-[15px] font-semibold">Same-day changes</h4>
        <p className="text-sm text-equine-inkMuted mt-1">These wait until your quiet hours end. Turn off any you don&apos;t want on your phone.</p>
        <ul className="mt-2 space-y-2">
          {sameDay.map((event) => {
            const on = view.same_day[event] !== false;
            return (
              <li key={event} className="flex flex-wrap items-center justify-between gap-2" data-testid={`phone-same-day-${event}`}>
                <span className="text-[15px] text-equine-ivory">{SAME_DAY_LABELS[event]}</span>
                <span className="flex items-center gap-2">
                  <span className="text-sm text-equine-ivory" aria-hidden="true">{on ? "On" : "Off"}</span>
                  <Switch checked={on} disabled={Boolean(busy)} aria-label={SAME_DAY_LABELS[event]}
                    onCheckedChange={(next) => save(event, next)} data-testid={`phone-switch-${event}`} />
                </span>
              </li>
            );
          })}
        </ul>
      </section>
      {error && <p role="alert" className="text-sm text-equine-ivory mt-3">{error}</p>}
    </Card>
  );
}
