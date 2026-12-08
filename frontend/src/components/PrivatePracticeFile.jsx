import React, { useEffect, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

export function PracticeFileChoice({ item, requestConfig, disabled, selection, onChange }) {
  const [reviewer, setReviewer] = useState(null);
  useEffect(() => {
    let live = true;
    setReviewer(null);
    api.get(`/practice-items/${encodeURIComponent(item.id)}/media-reviewer`, requestConfig)
      .then(({ data }) => { if (live) setReviewer(data); }).catch(() => {});
    return () => { live = false; };
  }, [item.id, item.version, requestConfig]);
  if (!reviewer?.reviewer_id) return null;
  return <fieldset disabled={disabled} className="space-y-2">
    <legend>Private practice photo (optional)</legend>
    <label>Choose a PNG up to 1 MiB
      <input type="file" accept="image/png" onChange={(event) => {
        const file = event.target.files?.[0];
        onChange(file ? { file, reviewer, version: item.version, accepted: false } : null);
      }} />
    </label>
    {selection && selection.version !== item.version && <p role="status">The item changed. Choose the photo again to confirm review.</p>}
    {selection && <label className="block"><input type="checkbox" checked={selection.accepted}
      onChange={(event) => onChange({ ...selection, accepted: event.target.checked })} />
      {" "}I agree to share this photo with {reviewer.reviewer_name || reviewer.reviewer_id} for private review of this
      practice report for seven days. I can withdraw consent in My lessons or Settings → Your data.
    </label>}
  </fieldset>;
}

export async function uploadPracticeFile(itemId, selection, attempt, config) {
  const { file, reviewer, version } = selection;
  if (!selection.accepted || file.size > 1048576 || !file.size || file.type !== "image/png") {
    throw new Error("Choose a PNG up to 1 MiB and confirm private review.");
  }
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  const sha256 = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
  const { data } = await api.post(`/practice-items/${encodeURIComponent(itemId)}/media-consents`, {
    version, report_request_id: attempt.id, mime_type: file.type, size: file.size, sha256,
    reviewer_id: reviewer.reviewer_id, purpose: reviewer.purpose, policy_version: reviewer.policy_version,
    expires_at: attempt.expiresAt, accepted: true,
  }, config);
  await api.put(`/practice-media/${encodeURIComponent(data.consent_id)}/file`, file,
    { ...config, headers: { "Content-Type": "image/png" } });
  return { consent_id: data.consent_id };
}

export function PrivatePracticeFile({ reportId, family }) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const { capture, requestConfig, locked } = useOperationalContext(() => setMessage(""));
  const act = async (withdraw) => {
    const current = capture();
    if (busy || !current()) return;
    setBusy(true);
    setMessage("");
    const path = `/practice-reports/${encodeURIComponent(reportId)}/file`;
    try {
      if (withdraw) {
        await api.delete(path, requestConfig);
        if (current()) setMessage("File access withdrawn.");
      } else {
        const { data } = await api.get(path, { ...requestConfig, responseType: "blob" });
        if (!current()) return;
        const url = URL.createObjectURL(data);
        const link = document.createElement("a");
        link.href = url;
        link.download = "practice.png";
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch {
      if (current()) setMessage("No private file is available to you for this report.");
    } finally {
      if (current()) setBusy(false);
    }
  };
  if (locked) return null;
  return <details><summary>Private attachment</summary>
    <button type="button" disabled={busy} onClick={() => act(false)}>Download private photo</button>
    {family && <button className="ml-3" type="button" disabled={busy} onClick={() => act(true)}>Withdraw file access</button>}
    {message && <p role="status">{message}</p>}
  </details>;
}
