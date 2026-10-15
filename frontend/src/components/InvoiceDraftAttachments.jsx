import React, { useEffect, useRef, useState } from "react";
import usePrivateAttachments from "../hooks/usePrivateAttachments";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { useAuth } from "../context/AuthContext";
import { activeBarn } from "../lib/api";
import { isMinorAccount } from "../lib/billingAccess";

export default function InvoiceDraftAttachments(props) {
  const user = useAuth()?.user;
  if (!user || isMinorAccount(user)) return null;
  return <PrivateInvoiceFiles key={JSON.stringify([user?.id, activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id,
    user?.role, user?.minor_status])} {...props} />;
}

function PrivateInvoiceFiles({ selected, onChange, onStatus, disabled }) {
  const files = usePrivateAttachments({ adapter: "invoice_composer", subjectId: null, recordId: null, sourceVersion: null });
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const gate = useRef(false);
  const scope = useOperationalContext(() => { gate.current = false; setError(""); setWorking(false); });
  useEffect(() => {
    onStatus({ ready: files.ready && !scope.locked, busy: files.busy || working, draftId: files.draftId,
      files: files.files, error: files.error });
  }, [files.ready, files.busy, files.draftId, files.files, files.error, working, scope.locked, onStatus]);
  const upload = async (event) => {
    const chosen = Array.from(event.target.files || []);
    event.target.value = "";
    if (!chosen.length || disabled || gate.current || !files.ready || scope.locked) return;
    if (chosen.length + selected.length > 20) { setError("An invoice can include up to 20 attachments."); return; }
    const current = scope.capture();
    gate.current = true; setWorking(true); setError("");
    try {
      for (const file of chosen) {
        const saved = await files.preserve(file);
        if (!current()) return;
        onChange((previous) => [...previous, { private_draft_id: files.draftId, private_attachment_id: saved.attachment_id }]);
      }
    } catch (failure) { if (current()) setError(failure.message || "The file could not be preserved. Keep the original available."); }
    finally { if (current()) { gate.current = false; setWorking(false); } }
  };
  const choose = (file, checked) => {
    if (checked && selected.length >= 20) { setError("An invoice can include up to 20 attachments."); return; }
    onChange((previous) => checked
      ? [...previous.filter((ref) => ref.private_attachment_id !== file.attachment_id), { private_draft_id: files.draftId, private_attachment_id: file.attachment_id }]
      : previous.filter((ref) => ref.private_attachment_id !== file.attachment_id));
  };
  const unavailable = selected.some((ref) => ref.private_draft_id !== files.draftId || !files.files.some((file) => file.attachment_id === ref.private_attachment_id));
  return <section className="md:col-span-4 border border-equine-hairline rounded-lg p-3" aria-label="Draft invoice attachments">
    <h3 className="text-sm font-medium">Attachments</h3>
    <p className="text-sm mt-1">Files stay private while you compose. Sending saves the draft, then asks you to review the files and recipient before sharing.</p>
    <p className="text-sm mt-1">PDF, JPEG, PNG, WebP or HEIC; up to 20 files, 20 MiB each.</p>
    {!files.ready && <p role="status">Preparing private file recovery…</p>}
    <label className="block mt-2 text-sm">Add files<input aria-label="Add invoice attachments" type="file" multiple accept="application/pdf,image/jpeg,image/png,image/webp,image/heic"
      disabled={disabled || !files.ready || files.busy || working || scope.locked} onChange={upload} className="block mt-1" /></label>
    <ul className="mt-2 space-y-2">{!scope.locked && files.files.map((file) => <li key={file.attachment_id}>
      <label className="flex gap-2 text-sm break-all"><input type="checkbox"
        checked={selected.some((ref) => ref.private_draft_id === files.draftId && ref.private_attachment_id === file.attachment_id)}
        disabled={disabled || !files.ready || files.busy || working} onChange={(event) => choose(file, event.target.checked)} />
        {file.name} · {file.state === "ready" ? "Privately saved" : "Saved on this device; upload needed"}</label>
    </li>)}</ul>
    {files.ready && unavailable && <p role="alert">A selected file is unavailable. Reopen its private recovery before saving this invoice.</p>}
    {files.files.some((file) => file.state !== "ready") && <button type="button" className="btn-secondary mt-2"
      disabled={disabled || !files.ready || files.busy || working || scope.locked}
      onClick={() => files.sync().catch(() => {})}>Retry file upload</button>}
    {(error || files.error) && <p role="alert" className="mt-2 text-sm">{error || files.error}</p>}
    {files.files.length > selected.length && <p className="text-sm mt-2">Unchecked files remain private and are not included in this invoice.</p>}
  </section>;
}
