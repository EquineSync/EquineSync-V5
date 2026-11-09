/**
 * PrivacyNudge — G0 Decision 7 (property/location privacy posture; G1 close-out A4).
 *
 * Shown at every flow that connects another person to the barn or to a
 * horse: staff and client invites, leasee grants, horse-ledger access
 * grants. It says, before the inviter sends anything, what the invited
 * person will be able to see and where those controls live. It never
 * blocks the action and it never claims more privacy than the settings
 * provide: barn locations and the map are visible only where sharing is
 * on (FD-2026-09-09-24); each horse's records only through the grants the
 * owner controls (FD-2026-09-09-27/28).
 */
import React from "react";
import { Link } from "react-router-dom";
import { ShieldAlert } from "lucide-react";

const COPY = {
  invite: "The person you invite will see what their role allows in this barn. Barn locations and the map are visible only where location sharing is on; each horse's records are visible only through grants its owner controls.",
  leasee: "A lessee sees this horse's care records for the period of the grant, and nothing about other horses. Barn locations and the map are visible only where location sharing is on.",
  ledger: "Whoever you grant will see this horse's ledger at the level you choose, and nothing about other horses. Identity-only fields can be redacted; material care history cannot be hidden.",
};

export default function PrivacyNudge({ context = "invite", tone = "dark", className = "" }) {
  const dark = tone === "dark";
  const frame = dark
    ? "border-equine-amber/40 bg-equine-amber/10 text-equine-inkMuted"
    : "border-equinesync-graphite/15 bg-equinesync-frost text-equinesync-graphite/80";
  const link = dark ? "text-equine-ink underline" : "text-equinesync-graphite underline";  // lilac measured under 2:1 here
  return (
    <div
      role="note"
      data-testid={`privacy-nudge-${context}`}
      className={`rounded-lg border px-3 py-2.5 text-[12.5px] leading-relaxed flex gap-2.5 ${frame} ${className}`}
    >
      <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
      <div>
        <div>{COPY[context] || COPY.invite}</div>
        <div className="mt-1">
          Review before you send: <Link to="/barn-locations" className={link} data-testid="privacy-nudge-locations">location sharing</Link>
          {" · "}
          <Link to="/settings" className={link} data-testid="privacy-nudge-settings">privacy settings</Link>
        </div>
      </div>
    </div>
  );
}
