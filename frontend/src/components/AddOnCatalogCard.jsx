// G1 A15 (V5F-097): the add-on catalog was served by GET /billing/addons and
// never shown. Read-only: buying an add-on is not wired here (the catalog
// read says so), so the card names what exists and what each one raises.
import React, { useEffect, useState } from "react";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

export const ADDON_LABELS = {
  additional_horse_standard: "Additional horse",
  additional_horse_starter: "Additional horse (Starter)",
  additional_horse_advanced: "Additional horse (Advanced)",
  additional_staff_seat: "Additional staff seat",
  additional_helper_seat: "Additional helper seat",
  additional_owner_manager_seat: "Additional owner-manager seat",
  elite_owner_manager_seat: "Owner-manager seat (Elite)",
  additional_lesson_participant: "Additional lesson participant",
  extra_storage: "Extra storage",
  custom_branding: "Custom branding",
  ai_owner_update_assistant: "AI owner-update assistant",
  quickbooks_integration: "QuickBooks integration",
};
const LIMIT_LABELS = { horse_limit: "horse limit", user_limit: "user limit", staff_limit: "staff seats", storage_gb_limit: "storage", lesson_participant_limit: "lesson participants" };
const humanize = (v) => String(v || "").replace(/_/g, " ");
export const addonLabel = (code) => ADDON_LABELS[code] || humanize(code).replace(/^\w/, (c) => c.toUpperCase());

export default function AddOnCatalogCard({ className = "" }) {
  const [addons, setAddons] = useState(null); // null = not loaded or not available

  useEffect(() => {
    let live = true;
    api.get("/billing/addons")
      .then((r) => { if (live) setAddons(Array.isArray(r.data?.addons) ? r.data.addons : []); })
      .catch(() => { if (live) setAddons(null); });
    return () => { live = false; };
  }, []);

  if (addons === null) return null;
  return (
    <Card hover={false} className={className} data-testid="subscription-addon-catalog">
      <div className="flex items-start justify-between gap-3 mb-3 flex-wrap">
        <div>
          <h3 className="font-display text-2xl text-equine-ink">Add-ons</h3>
          <div className="text-[12.5px] text-equine-inkMuted">What can be added to a plan. Ask the barn's billing contact to add one; purchases are not made from this page.</div>
        </div>
        <StatusPill tone="neutral">{addons.length} available</StatusPill>
      </div>
      {addons.length === 0 ? (
        <div className="text-[13px] text-equine-inkMuted py-3" data-testid="subscription-addon-catalog-empty">No add-ons are offered on this plan.</div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
          {addons.map((a) => (
            <div key={a.addon_code} className="rounded-lg border border-equine-hairline bg-equine-hairline/25 px-3 py-2" data-testid={`subscription-addon-${a.addon_code}`}>
              <div className="text-[13.5px] text-equine-ink">{addonLabel(a.addon_code)}</div>
              <div className="text-[12px] text-equine-inkMuted">
                {[a.limit_field ? `raises the ${LIMIT_LABELS[a.limit_field] || humanize(a.limit_field)}` : null, a.recurring ? "recurring" : "one-time", a.billing_channel ? `billed via ${humanize(a.billing_channel)}` : null].filter(Boolean).join(" · ")}
              </div>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
