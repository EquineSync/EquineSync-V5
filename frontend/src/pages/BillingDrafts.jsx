import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api, activeBarn, money } from "../lib/api";
import { isMinorAccount } from "../lib/billingAccess";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { Card, PageHeader } from "../components/Primitives";
import { NewInvoiceForm } from "./Billing";
import InvoiceDocumentActions from "../components/InvoiceDocumentActions";

export default function BillingDrafts() {
  const { user } = useAuth() || {};
  const allowed = !isMinorAccount(user) && user?.billing_capabilities?.draft_invoices === true;
  if (!allowed) return <div role="alert">Invoice draft preparation is not available for your current account and facility.
    {user?.billing_capabilities?.manage_invoices && <Link to="/billing"> Open Billing</Link>}
  </div>;
  return <DraftWorkspace key={JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id, user?.role, allowed])} />;
}

function DraftWorkspace() {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const scope = useOperationalContext(() => { setRows(null); setError(""); });
  const { capture, requestConfig, locked, lock } = scope;
  useEffect(() => {
    if (locked) return undefined;
    let alive = true; const current = capture();
    setRows(null); setError("");
    api.get("/billing/drafts", requestConfig).then(({ data }) => {
      if (!alive || !current()) return;
      if (!Array.isArray(data) || data.some((row) => !row?.id || row.status !== "draft")) throw new Error("Invalid draft list");
      setRows(data);
    }).catch((failure) => {
      if (!alive || !current()) return;
      setRows(null);
      if ([401, 403].includes(failure?.response?.status)) lock();
      else setError("Your draft list could not be confirmed. No invoice was created or sent.");
    });
    return () => { alive = false; };
  }, [revision, capture, requestConfig, locked, lock]);
  if (locked) return <p role="alert">This private workspace is locked. Reopen it after your current access is verified.</p>;
  return <div className="max-w-5xl mx-auto space-y-6">
    <PageHeader eyebrow="Preparation" title="Invoice drafts" subtitle="Prepare your own drafts for an authorized issuer to review and send." />
    <p className="text-sm">Saving here creates an unsent draft. It does not notify a payer or record a payment.</p>
    <NewInvoiceForm draftOnly draftScope={scope} onAccessDenied={lock} onCreated={() => setRevision((n) => n + 1)} />
    {error && <div role="alert">{error}<button type="button" className="btn-secondary ml-2" onClick={() => setRevision((n) => n + 1)}>Check draft list</button></div>}
    {rows === null && !error && <p role="status">Loading your drafts…</p>}
    {rows?.length === 0 && <p>No unsent drafts prepared by you in this facility.</p>}
    {rows?.map((invoice) => <Card key={invoice.id} data-testid={`prepared-draft-${invoice.id}`}>
      <h2>{invoice.invoice_number || "Invoice draft"} · Draft</h2>
      <p>{invoice.owner_name || "Selected payer"}{invoice.horse_name ? ` · ${invoice.horse_name}` : ""}</p>
      <p>{money(invoice.total)} · Not sent</p>
      <dl><dt>Invoice date</dt><dd>{invoice.issue_date || "Not provided"}</dd><dt>Due date</dt><dd>{invoice.due_date || "Requires issuer review"}</dd></dl>
      <ul>{(invoice.items || []).map((item, index) => <li key={index}>{item.description} · {money(item.amount)}</li>)}</ul>
      <InvoiceDocumentActions invoiceId={invoice.id} invoiceNumber={invoice.invoice_number} />
    </Card>)}
  </div>;
}
