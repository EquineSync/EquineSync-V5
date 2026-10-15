import React, { useEffect, useRef, useState } from "react";
import { activeBarn, api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

export const invoiceAttachmentList = (value) => Array.isArray(value) && value.every((file) =>
  file && typeof file.id === "string" && file.id && typeof file.name === "string" && file.name &&
  Number.isSafeInteger(file.size) && file.size >= 0 && typeof file.type === "string" &&
  /^[a-f0-9]{64}$/.test(file.sha256 || "")) ? value : null;

const fileName = (name) => name.replace(/[\u0000-\u001f\u007f/\\]/g, "_").slice(0, 180) || "invoice-attachment";

function useAttachmentContext() {
  const user = useAuth()?.user;
  return { allowed: Boolean(user) && !isMinorAccount(user),
    identity: [user?.id, activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id, user?.role, user?.minor_status] };
}

export default function InvoiceAttachments(props) {
  const context = useAttachmentContext();
  if (!context.allowed) return null;
  return <AttachmentDownloads key={JSON.stringify([...context.identity, props.invoiceId, props.attachments])} {...props} />;
}

function AttachmentDownloads({ invoiceId, attachments }) {
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState("");
  const gate = useRef(false);
  const scope = useOperationalContext(() => { gate.current = false; setBusy(null); setError(""); });
  const files = invoiceAttachmentList(attachments);
  const sourceKey = JSON.stringify([invoiceId, attachments]);
  const latestSource = useRef(sourceKey); latestSource.current = sourceKey;
  if (scope.locked || !attachments?.length) return null;
  const download = async (file) => {
    if (gate.current || scope.locked) return;
    const current = scope.capture();
    gate.current = true; setBusy(file.id); setError("");
    try {
      const response = await api.get(`/invoices/${encodeURIComponent(invoiceId)}/attachments/${encodeURIComponent(file.id)}`,
        { ...scope.requestConfig, responseType: "blob" });
      if (!current() || latestSource.current !== sourceKey) return;
      if (!(response.data instanceof Blob)) throw new Error("Invalid file response");
      const url = URL.createObjectURL(response.data);
      try {
        const link = document.createElement("a");
        link.href = url; link.download = fileName(file.name); link.click();
      } finally { URL.revokeObjectURL(url); }
    } catch {
      if (current()) setError("This attachment is unavailable. Refresh the invoice and check your current access.");
    } finally {
      if (current()) { gate.current = false; setBusy(null); }
    }
  };
  return <section className="mt-3 border-t border-equine-hairline pt-3" aria-label="Invoice attachments">
    <h3 className="text-sm font-medium">Attachments</h3>
    {!files ? <p role="status">Attachment details are unavailable. Refresh this invoice.</p> : <ul className="mt-2 space-y-2">
      {files.map((file) => <li key={file.id}><button type="button" className="underline text-sm break-all"
        disabled={Boolean(busy)} onClick={() => download(file)}>{busy === file.id ? "Downloading…" : `Download ${file.name}`}</button></li>)}
    </ul>}
    {error && <p role="alert" className="text-sm mt-2">{error}</p>}
  </section>;
}

// This is a fresh, current-payer review. Approval is deliberately not private
// draft state: reopening or a source change always requires another choice.
export function InvoiceAttachmentReview(props) {
  const context = useAttachmentContext();
  if (!context.allowed) return null;
  return <AttachmentReviewWorkspace key={JSON.stringify([...context.identity, props.invoice.id, props.invoice.owner_id, props.invoice.attachment_version])} {...props} />;
}

function AttachmentReviewWorkspace({ invoice, onConfirm, onCancel }) {
  const [review, setReview] = useState(null);
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const gate = useRef(false);
  const scope = useOperationalContext(() => { gate.current = false; setBusy(false); setReview(null); setConfirmed(false); });
  const { capture, requestConfig, locked } = scope;
  const sourceKey = JSON.stringify([invoice.id, invoice.owner_id, invoice.attachment_version]);
  const currentReview = review?.sourceKey === sourceKey ? review.data : null;
  useEffect(() => {
    let mounted = true;
    const current = capture();
    setReview(null); setConfirmed(false); setError("");
    if (locked) return undefined;
    api.get(`/invoices/${encodeURIComponent(invoice.id)}/attachment-review`, requestConfig).then(({ data }) => {
      if (!mounted || !current()) return;
      if (data?.invoice_id !== invoice.id || !invoiceAttachmentList(data.attachments)?.length ||
          !data.payer?.id || typeof data.payer.display_name !== "string" || !data.payer.display_name.trim() ||
          !/^[a-f0-9]{64}$/.test(data.attachment_review_hash || "")) throw new Error("Invalid review");
      setReview({ sourceKey, data });
    }).catch(() => { if (mounted && current()) setError("The current attachments and recipient could not be verified. Refresh the invoice before sending."); });
    return () => { mounted = false; };
  }, [invoice.id, sourceKey, capture, requestConfig, locked]);
  const confirm = async () => {
    if (!currentReview || !confirmed || gate.current || scope.locked) return;
    const current = scope.capture();
    if (!current()) return;
    gate.current = true; setBusy(true);
    try { await onConfirm(currentReview); } finally { if (current()) { gate.current = false; setBusy(false); } }
  };
  return <section role="dialog" aria-label="Review invoice attachments" className="rounded-xl border border-equine-hairline p-4 mb-4">
    <h2 className="font-semibold">Review attachments before sending</h2>
    {invoice.status === "draft" && <p className="mt-1 text-sm">This invoice is saved as an unsent draft. Cancel keeps the draft without sharing it.</p>}
    {!currentReview && !error && !scope.locked && <p role="status">Loading current attachments and recipient…</p>}
    {scope.locked && <p role="status">This review is locked. Reopen after confirming your current access.</p>}
    {error && <p role="alert">{error}</p>}
    {currentReview && !scope.locked && <>
      <p className="mt-2">Recipient: {currentReview.payer.display_name}</p>
      <InvoiceAttachments invoiceId={invoice.id} attachments={currentReview.attachments} />
      <label className="flex gap-2 mt-3"><input type="checkbox" checked={confirmed} disabled={busy}
        onChange={(event) => setConfirmed(event.target.checked)} />I reviewed these files and approve sharing them with this recipient.</label>
    </>}
    <div className="flex gap-3 mt-3">
      <button type="button" className="btn-primary" disabled={!confirmed || !currentReview || busy || scope.locked} onClick={confirm}>Continue to send</button>
      <button type="button" className="btn-secondary" disabled={busy} onClick={onCancel}>Cancel</button>
    </div>
  </section>;
}
