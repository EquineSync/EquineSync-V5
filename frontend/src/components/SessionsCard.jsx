// G1 A11 (V5F-014): "sign out everywhere" on the existing logout-all API.
// The server ends every other session on its next request (A12); this
// device is signed out locally right after.
import React, { useState } from "react";
import { LogOut } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { Card } from "./Primitives";

export default function SessionsCard() {
  const { logout } = useAuth();
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);

  const signOutEverywhere = async () => {
    setBusy(true);
    try {
      await api.post("/auth/logout-all");
      toast.success("Signed out on every device.");
      await logout();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not sign out everywhere.");
      setBusy(false);
    }
  };

  return (
    <Card className="mt-6" data-testid="sessions-card">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div className="flex-1 min-w-[min(260px,100%)]">
          <div className="label-eyebrow">Sessions</div>
          <h3 className="font-display text-2xl text-equine-ivory mt-1">Sign out everywhere</h3>
          <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">
            Ends your session on every phone, tablet and browser at once, including this one. Use it if a device is lost or you signed in somewhere shared. Other devices are signed out on their next request.
          </p>
        </div>
        {!confirm ? (
          <button type="button" onClick={() => setConfirm(true)} data-testid="sessions-sign-out-everywhere" className="btn-secondary inline-flex items-center gap-2 whitespace-nowrap">
            <LogOut className="w-4 h-4" /> Sign out everywhere
          </button>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={signOutEverywhere} disabled={busy} data-testid="sessions-confirm" className="btn-primary inline-flex items-center gap-2 whitespace-nowrap disabled:opacity-50">
              {busy ? "Signing out…" : "Yes, sign out everywhere"}
            </button>
            <button type="button" onClick={() => setConfirm(false)} disabled={busy} data-testid="sessions-cancel" className="btn-secondary">Cancel</button>
          </div>
        )}
      </div>
    </Card>
  );
}
