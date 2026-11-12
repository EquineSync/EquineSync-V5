import React, { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { Trash2 } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { api, tokens } from "../lib/api";
import { Card, PageHeader } from "../components/Primitives";

// The legal page promises in-app deletion at "Settings, Account, Delete account" (LegalPage.jsx), and the lead ruled
// on 12 Nov 2026 that an owner who signs up and decides not to pay must be able to leave. This page sits under
// /settings, which PaymentGate already lets that owner reach (lib/paymentGatePaths.js), and POST /account/delete is on
// routes/account.py, which no payment gate covers. The server decides who may delete (core/account_lifecycle.py
// deletion_gate); a refusal is shown in its words.
export const CONFIRM_WORD = "DELETE";
const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2.5 text-equine-ivory placeholder:text-equine-inkMuted focus:border-equine-lilac outline-none text-[14px] min-h-[44px]";

const refusal = (err) => {
  const detail = err?.response?.data?.detail;
  if (detail && typeof detail === "object" && detail.message) return detail.message;
  return typeof detail === "string" ? detail : "Your account could not be deleted. Please try again or contact support.";
};

export default function DeleteAccount() {
  const { logout } = useAuth();
  const navigate = useNavigate();
  const [typed, setTyped] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState("");
  const busy = useRef(false);
  const confirmed = typed.trim() === CONFIRM_WORD;

  const deleteAccount = async (event) => {
    event.preventDefault();
    if (busy.current || !confirmed) return;
    busy.current = true; setDeleting(true); setError("");
    try {
      await api.post("/account/delete", { confirm: true });
    } catch (err) {
      setError(refusal(err));
      busy.current = false; setDeleting(false);
      return;
    }
    // The account is gone and its sessions are revoked: sign out on this device, and clear it here even if the
    // sign-out's own calls fail now that the account no longer exists.
    try { await logout(); } catch { /* the local clear below still runs */ }
    tokens.clear();
    toast.success("Your account has been deleted.");
    navigate("/login", { replace: true });
  };

  return (
    <div data-testid="delete-account-page">
      <PageHeader eyebrow="Settings · Account" title="Delete account" subtitle="Close your EquineSync account." />
      <Card className="!border-equine-clay/30">
        <p className="text-sm text-equine-inkMuted">
          Deleting your account signs you out everywhere and removes your identifying details at once. This cannot be
          undone.
        </p>
        <form onSubmit={deleteAccount} className="mt-4">
          <label htmlFor="delete-account-confirm" className="block text-sm text-equine-inkMuted">
            Type {CONFIRM_WORD} to confirm
          </label>
          <input id="delete-account-confirm" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off"
            autoCapitalize="characters" autoCorrect="off" spellCheck={false} disabled={deleting}
            data-testid="delete-account-confirm" className={`${input} mt-2 max-w-xs`} />
          <button type="submit" disabled={deleting || !confirmed} aria-busy={deleting} data-testid="delete-account-submit"
            className="btn-secondary inline-flex items-center gap-2 mt-4 text-equine-clay border-equine-clay/60 disabled:opacity-50">
            <Trash2 className="w-4 h-4" aria-hidden="true" /> {deleting ? "Deleting…" : "Delete my account"}
          </button>
        </form>
        {error && <p role="alert" className="mt-4 text-sm text-equine-clay" data-testid="delete-account-error">{error}</p>}
      </Card>
    </div>
  );
}
