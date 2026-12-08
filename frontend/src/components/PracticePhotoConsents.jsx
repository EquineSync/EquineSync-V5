import React, { useState } from "react";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { activeBarn, api } from "../lib/api";

function GrantorConsents() {
  const { capture, requestConfig, locked, lock } = useOperationalContext();
  const [rows, setRows] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  async function load(withdrawId) {
    if (locked || busy) return;
    const current = capture();
    setBusy(true);
    setMessage("");
    try {
      if (withdrawId) {
        await api.delete("/practice-media/" + encodeURIComponent(withdrawId), requestConfig);
        if (!current()) return;
      }
      const { data } = await api.get("/my-practice-photo-consents", requestConfig);
      if (!current()) return;
      if (!Array.isArray(data) || !data.every(row => typeof row?.consent_id === "string" &&
        Number.isFinite(Date.parse(row.granted_at)))) throw new Error("Invalid consent list");
      setRows(data);
      if (withdrawId) setMessage("Photo consent withdrawn.");
    } catch (error) {
      if (!current()) return;
      setRows(null);
      if (error?.response?.status === 401) lock();
      else setMessage("Could not confirm the current consents. Check again.");
    } finally {
      if (current()) setBusy(false);
    }
  }
  if (locked) return null;
  return <section className="my-4" aria-label="Practice photo consents">
    <button type="button" className="btn-secondary" disabled={busy} onClick={() => load()}>
      {rows ? "Refresh practice photo consents" : "Manage practice photo consents"}</button>
    {message && <p role="status">{message}</p>}
    {rows && (rows.length ? <ul>{rows.map(row => <li className="mt-2" key={row.consent_id}>
      {row.former_barn ? "Granted at a former barn" : "Granted"}{" "}
      <time dateTime={row.granted_at}>{new Date(row.granted_at).toLocaleString()}</time>{" "}
      <button type="button" className="underline" disabled={busy} onClick={() => load(row.consent_id)}>
        Withdraw photo consent ending {row.consent_id.slice(-8)}</button>
    </li>)}</ul> : <p>No outstanding practice photo consents in this barn.</p>)}
  </section>;
}

export default function PracticePhotoConsents() {
  const { user } = useAuth();
  if (!user?.id) return null;
  const barn = activeBarn?.get?.() || user.barn_id || user.primary_barn_id;
  return <GrantorConsents key={JSON.stringify([user.id, barn, user.role, user.platform_role, user.minor_status])} />;
}
