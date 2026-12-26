/**
 * AuditOutcomePill — how an audit row ended, for the admin activity lists.
 *
 * Only `success` is quiet. Any other stored outcome shows its own word, the
 * one the audit log page shows, so a refused, failed or uncertain action, or
 * the `.intent` row written before an action runs, never reads as done.
 * Approved palette only (Admin Portal guardrail): no red/amber tokens.
 */
import React from "react";

const DENIED = "bg-equinesync-slate text-equinesync-onAction border-equinesync-slate";
const CALM = "bg-equinesync-lilac/40 text-equinesync-graphite border-equinesync-slate/30";

// A row with no stored outcome can still carry a status that says it was not served.
const FROM_STATUS = { 403: "denied", 404: "not_found" };

export default function AuditOutcomePill({ outcome, status }) {
  const slug = String(outcome || FROM_STATUS[status] || "success").toLowerCase();
  if (slug === "success") return null;
  const words = slug.replace(/_/g, " ");
  return (
    <span
      className={`inline-block whitespace-nowrap px-2 py-0.5 rounded-full text-[14px] tracking-wide uppercase border ${slug === "denied" ? DENIED : CALM}`}
      data-tone={slug.replace(/_/g, "-")}
    >
      {words.charAt(0).toUpperCase() + words.slice(1)}
    </span>
  );
}
