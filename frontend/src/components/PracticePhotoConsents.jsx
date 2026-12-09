import React, { useEffect, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { activeBarn, api } from "../lib/api";
import { ROLE_PROFILE_ROLES, SERVICE_PROVIDER_ROLES } from "../lib/roleLanding";

const recognizedRoles = new Set(["admin", ...Object.values(ROLE_PROFILE_ROLES).flat(), ...SERVICE_PROVIDER_ROLES]);

const labelOk = (value, limit) => value === undefined || (typeof value === "string" && value.trim() !== "" && value.length <= limit);

async function readConsents(config) {
  const { data } = await api.get("/my-practice-photo-consents", config);
  if (!Array.isArray(data) || !data.every(row =>
    typeof row?.consent_id === "string" && /^[a-f0-9]{64}$/.test(row.consent_id) &&
    typeof row.granted_at === "string" && Number.isFinite(Date.parse(row.granted_at)) &&
    (row.former_barn === undefined || typeof row.former_barn === "boolean") &&
    labelOk(row.item_text, 60) && labelOk(row.rider_name, 200) && labelOk(row.reviewer_name, 200)
  )) throw new Error("Invalid consent list");
  return data;
}

// The item, rider and reviewer the server could name from what this person already sees; the date always.
function describe(row) {
  const parts = [];
  if (!row.item_text) return parts;  // the server names a rider or reviewer only with the item
  parts.push(`“${row.item_text}”` + (row.rider_name ? ` for ${row.rider_name}` : ""));
  if (row.reviewer_name) parts.push(`Reviewer: ${row.reviewer_name}`);
  return parts;
}

function ConsentRow({ row, busy, onWithdraw }) {
  const granted = row.former_barn ? "Granted at a former barn" : "Granted";
  const when = new Date(row.granted_at).toLocaleString();
  const parts = describe(row);
  const summary = [...parts, `${granted.toLowerCase()} ${when}`].join(". ");
  return <li className="mt-2">
    {parts.length > 0 && <span className="font-medium">{parts.join(". ")}. </span>}
    {granted} <time dateTime={row.granted_at}>{when}</time>{" "}
    <button type="button" className="underline" disabled={busy} aria-label={`Withdraw photo consent: ${summary}`}
      onClick={() => onWithdraw(row.consent_id)}>Withdraw</button>{" "}
    <span className="text-[12px] text-equine-inkMuted">Reference ending {row.consent_id.slice(-8)}</span>
  </li>;
}

function GrantorConsents() {
  const { capture, requestConfig, locked, lock } = useOperationalContext();
  const [rows, setRows] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [withdrawn, setWithdrawn] = useState(false);
  useEffect(() => {
    if (locked) return;
    const current = capture();
    readConsents(requestConfig).then(data => {
      if (current()) setRows(data);
    }).catch(error => {
      if (current() && error?.response?.status === 401) lock();
    });
  }, [capture, requestConfig, locked, lock]);

  async function load(withdrawId) {
    if (locked || busy) return;
    const current = capture();
    setBusy(true);
    setMessage("");
    try {
      if (withdrawId) {
        await api.delete("/practice-media/" + encodeURIComponent(withdrawId), requestConfig);
        if (!current()) return;
        setWithdrawn(true);
        setRows(null);
      }
      const data = await readConsents(requestConfig);
      if (!current()) return;
      setRows(data);
    } catch (error) {
      if (!current()) return;
      setRows(null);
      if (error?.response?.status === 401) lock();
      else setMessage("Could not confirm the current consents. Check again.");
    } finally {
      if (current()) setBusy(false);
    }
  }
  if (locked || (!rows?.length && !withdrawn && !message)) return null;
  return <section className="my-4" aria-label="Practice photo consents">
    <button type="button" className="btn-secondary" disabled={busy} onClick={() => load()}>
      Refresh practice photo consents</button>
    {withdrawn && <p role="status">Photo consent withdrawn.</p>}
    {message && <p role="status">{message}</p>}
    {rows && (rows.length ? <ul>{rows.map(row =>
      <ConsentRow key={row.consent_id} row={row} busy={busy} onWithdraw={load} />)}</ul>
      : <p>No outstanding practice photo consents to withdraw here.</p>)}
  </section>;
}

export default function PracticePhotoConsents() {
  const { user } = useAuth();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  if (typeof user?.id !== "string" || !user.id.trim() || typeof barn !== "string" || !barn.trim() ||
      !recognizedRoles.has(user.role)) return null;
  return <GrantorConsents key={JSON.stringify([user.id, barn, user.role, user.platform_role, user.minor_status])} />;
}
