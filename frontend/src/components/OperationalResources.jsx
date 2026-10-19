import React from "react";
import { Link } from "react-router-dom";
import { getOperationalResources } from "../lib/operationalResources";

export default function OperationalResources({ user, barnId, locked = false }) {
  const entries = getOperationalResources({ user, barnId, locked });
  if (!entries.length) return null;
  return <nav aria-label="Operational resources" className="flex flex-wrap gap-2 mb-5">
    {entries.map(entry => <Link key={entry.to} to={entry.to} className="inline-flex items-center rounded-lg border border-equine-hairline px-3 min-h-[44px] text-[12px] text-equine-ink hover:border-equine-lilac focus-visible:outline focus-visible:outline-2 focus-visible:outline-equine-lilac">{entry.label}</Link>)}
  </nav>;
}
