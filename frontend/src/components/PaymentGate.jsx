import { Navigate, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";

// Founder, 10 Nov 2026: payment info before access. A self-serve horse owner with no paid plan in force (the server's
// payment_required, core/paywall_gate.py) reaches billing and settings only; the API refuses them 402 either way.
export const PAYMENT_REQUIRED_PATHS = ["/billing/subscription", "/settings"];

export default function PaymentGate({ children }) {
  const { user } = useAuth();
  const { pathname } = useLocation();
  if (user?.payment_required === true && !PAYMENT_REQUIRED_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`))) {
    return <Navigate to="/billing/subscription" replace />;
  }
  return children;
}
