import React, { useCallback, useEffect, useRef, useState } from "react";
import { activeBarn, api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// Documents are fetched only by an explicit action, with current authorization.
// They never use a public URL or change the invoice's viewed/payment state.
export default function InvoiceDocumentActions(props) {
  const user = useAuth()?.user;
  if (!user || isMinorAccount(user)) return null;
  const identity = [user.id, activeBarn?.get?.() || user.barn_id || user.primary_barn_id,
    user.role, user.minor_status, props.invoiceId];
  return <DocumentActions key={JSON.stringify(identity)} {...props} />;
}

function DocumentActions({ invoiceId, invoiceNumber }) {
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState("");
  const gate = useRef(false);
  const pendingWindow = useRef(null);
  const urls = useRef(new Set());
  const clear = useCallback(() => {
    pendingWindow.current?.close(); pendingWindow.current = null;
    urls.current.forEach((url) => URL.revokeObjectURL(url)); urls.current.clear();
  }, []);
  const scope = useOperationalContext(() => { clear(); gate.current = false; setBusy(null); setError(""); });
  useEffect(() => () => clear(), [clear]);
  const open = async (download) => {
    if (gate.current || scope.locked) return;
    const current = scope.capture();
    let popup = null;
    if (!download) {
      popup = window.open("about:blank", "_blank");
      if (!popup) { setError("Your browser blocked the PDF tab. Allow it or use Download invoice PDF."); return; }
      popup.opener = null;
      pendingWindow.current = popup;
    }
    gate.current = true; setBusy(download ? "download" : "view"); setError("");
    try {
      const { data } = await api.get(`/invoices/${encodeURIComponent(invoiceId)}/document${download ? "?download=true" : ""}`,
        { ...scope.requestConfig, responseType: "blob" });
      if (!current()) return;
      if (!(data instanceof Blob) || data.type.split(";")[0] !== "application/pdf" || !data.size) throw new Error("Invalid document");
      const url = URL.createObjectURL(data); urls.current.add(url);
      if (download) {
        const link = document.createElement("a"); link.href = url;
        link.download = `${String(invoiceNumber || "invoice").replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 80)}.pdf`;
        link.click(); URL.revokeObjectURL(url); urls.current.delete(url);
      } else {
        if (popup.closed) { URL.revokeObjectURL(url); urls.current.delete(url); return; }
        popup.location.replace(url); pendingWindow.current = null;
      }
    } catch {
      popup?.close();
      if (current()) setError("The invoice document is unavailable. Refresh this invoice and check your current access.");
    } finally {
      if (pendingWindow.current === popup) pendingWindow.current = null;
      if (current()) { gate.current = false; setBusy(null); }
    }
  };
  if (scope.locked) return null;
  return <section className="mt-3 border-t border-equine-hairline pt-3" aria-label="Invoice document">
    <div className="flex flex-wrap gap-3">
      <button type="button" className="btn-secondary text-sm" disabled={Boolean(busy)} onClick={() => open(false)}>
        {busy === "view" ? "Opening PDF…" : "View / print invoice PDF"}
      </button>
      <button type="button" className="btn-secondary text-sm" disabled={Boolean(busy)} onClick={() => open(true)}>
        {busy === "download" ? "Downloading…" : "Download invoice PDF"}
      </button>
    </div>
    <p className="text-xs text-equine-inkMuted mt-2">The PDF identifies drafts and preserves the original issued copy when available. Use your PDF viewer to print. Check Billing for current balances and corrections.</p>
    {error && <p role="alert" className="text-sm mt-2">{error}</p>}
  </section>;
}
