/**
 * Settings → Rider health (FF-48-R005; lead 9 Nov 2026, read-back plan part B). Shown only while the rider-health
 * switch is on: every /api/rider-health route answers 404 when AI_FEATURES does not name rider_health.
 */
import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Card } from "./Primitives";
import { api } from "../lib/api";

export default function RiderHealthCard({ className = "" }) {
  const [on, setOn] = useState(false);
  useEffect(() => {
    let alive = true;
    api.get("/rider-health/consent-text")
      .then(() => { if (alive) setOn(true); })
      // Shown only when the check succeeds (lead, 11 Nov 2026): a 404 means the switch is off, and a server error or
      // no network is not "on" either. Someone who opens the page another way still sees it explain the error.
      .catch(() => { if (alive) setOn(false); });
    return () => { alive = false; };
  }, []);
  if (!on) return null;
  return (
    <Card className={className} data-testid="rider-health-card">
      <div className="label-eyebrow">Your health data</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1">Rider health</h3>
      <p className="text-equine-inkMuted text-[13.5px] mt-2 max-w-xl">
        See the ride readings you chose to save from Apple Health, turn a type off, or delete them. Only you can see them.
      </p>
      <Link to="/rider-health" className="btn-secondary inline-flex mt-3" data-testid="rider-health-link">Open</Link>
    </Card>
  );
}
