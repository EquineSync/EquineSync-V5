import { useEffect } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { IN_FORCE_STATUSES, PAYMENT_REQUIRED_PATHS, allowedWhilePaymentRequired } from "../lib/paymentGatePaths";

// Founder, 10 Nov 2026: payment info before access. A self-serve horse owner with no paid plan in force (the server's
// payment_required, core/paywall_gate.py) reaches billing, the checkout return and settings only; the API refuses
// them 402 either way.
export { PAYMENT_REQUIRED_PATHS };

export default function PaymentGate({ children }) {
  const { user } = useAuth();
  const { pathname } = useLocation();
  if (user?.payment_required === true && !allowedWhilePaymentRequired(pathname)) {
    return <Navigate to="/billing/subscription" replace />;
  }
  return children;
}

// Once a billing screen reads a subscription in force, re-read the signed-in account so the gate opens without a
// reload (the webhook can land after Stripe returns the person to the app). A workspace read-only after its free period
// is waiting too: its banner and the plan page's note go once the account is re-read. Its free period's row still
// reads "active" after the end, so the plan that replaces it arrives "active" as well: a new row (``row``, the
// subscription read) re-reads the account again.
export function useRefreshWhenPaid(status, row) {
  const { user, refreshMe } = useAuth();
  const waiting = user?.payment_required === true || user?.free_period_read_only === true;
  const rowRead = row ? `${row.created_at || ""}|${row.updated_at || ""}` : "";
  useEffect(() => {
    if (waiting && IN_FORCE_STATUSES.has(status) && refreshMe) refreshMe();
  }, [waiting, status, rowRead, refreshMe]);
}
