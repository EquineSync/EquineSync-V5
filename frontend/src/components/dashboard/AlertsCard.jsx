import React from "react";
import { Link } from "react-router-dom";
import { Card } from "../Primitives";
import {
  Pill, BedDouble, AlertTriangle, Receipt, ClipboardCheck, ChevronRight,
} from "lucide-react";
import { facilityBillingDisplay } from "../../lib/facilityBillingSummary";

const TONES = {
  warning:  "text-equine-clay",
  clay:     "text-equine-clay",
  sage:     "text-equine-sage",
  lilac:    "text-equine-lavender",
  critical: "text-equine-clay",
};

// Attention colours mean "look at this". A warning row whose count is 0 has
// nothing to look at, so its icon drops to the neutral inkMuted tone
// (4.63:1 on the soft tile, over the 3:1 an icon needs) instead of clay.
const NEUTRAL_TONE = "text-equine-inkMuted";

const AlertRow = ({ icon: Icon, tone, attention = true, title, desc, to, testid }) => (
  <li>
    <Link
      to={to || "#"}
      data-testid={testid}
      className={`flex ${desc ? "items-start" : "items-center"} gap-4 p-3 -mx-3 rounded-xl hover:bg-equine-soft/60 transition-colors`}
    >
      <div className="w-10 h-10 rounded-xl bg-equine-soft border border-equine-graphite/40 flex items-center justify-center flex-shrink-0">
        <Icon
          strokeWidth={1.5}
          data-testid={testid ? `${testid}-icon` : undefined}
          className={`w-5 h-5 ${attention ? TONES[tone] : NEUTRAL_TONE}`}
        />
      </div>
      <div className="flex-1 min-w-0">
        <div className="text-equine-ivory text-[14px]">{title}</div>
        {/* R003-3 (SQ4): a row says only what was read; with nothing more to say it shows no second line. */}
        {desc && <div className="text-equine-inkMuted text-[12.5px] mt-0.5">{desc}</div>}
      </div>
      <ChevronRight strokeWidth={1.5} className="w-4 h-4 text-equine-inkMuted mt-3 flex-shrink-0" />
    </Link>
  </li>
);

const AlertsCard = ({ summary, summaryFailed = false }) => {
  const billing = facilityBillingDisplay(summary, summaryFailed);
  const count = (key) => Number(summary?.[key]) || 0;
  return (
  <Card hover={false} className="mb-12 animate-fade-in-delay-2" data-testid="alerts-card">
    <ul className="space-y-1">
      <AlertRow
        testid="alert-meds"
        icon={Pill}
        tone="warning"
        attention={count("meds_due") > 0 || count("meds_missed") > 0}
        title={`${summary?.meds_due ?? 0} medications scheduled today`}
        desc={`${summary?.meds_missed ?? 0} missed earlier — review treatment log.`}
        to="/medications"
      />
      <AlertRow
        testid="alert-stall-rest"
        icon={BedDouble}
        tone="critical"
        attention={count("stall_rest") > 0}
        title={`${summary?.stall_rest ?? 0} horses on stall rest`}
        to="/stall-rest"
      />
      <AlertRow
        testid="alert-incidents"
        icon={AlertTriangle}
        tone="warning"
        attention={count("open_incidents") > 0}
        title={`${summary?.open_incidents ?? 0} open incidents`}
        to="/incidents"
      />
      {billing.visible && <AlertRow
        testid="alert-billing"
        icon={Receipt}
        tone="lilac"
        title={billing.alertTitle}
        desc={billing.alertDescription}
        to="/billing"
      />}
      <AlertRow
        testid="alert-owner-approvals"
        icon={ClipboardCheck}
        tone="sage"
        title="Owner approvals pending"
        desc={`${summary?.pending_service_requests ?? 0} service requests awaiting decision.`}
        to="/owner-portal"
      />
    </ul>
  </Card>
  );
};

export default AlertsCard;
