import React, { useEffect, useState } from "react";
import { Outlet } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import AccountAgreements, { presentedAgreements, uncheckedAgreements } from "./AccountAgreements";

function GuardianAgreement({ request, onAccepted }) {
  const [agreements, setAgreements] = useState(uncheckedAgreements);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const invitation = Boolean(request.invite_id);
  const id = request.invite_id || request.consent_id;
  async function accept(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const route = invitation ? "invitation-agreements" : "account-agreements";
      await api.post("/student-profiles/" + encodeURIComponent(request.student_id) + "/" + route + "/"
        + encodeURIComponent(id), presentedAgreements(agreements));
      onAccepted(request);
    } catch (failure) {
      const detail = failure?.response?.data?.detail;
      if (detail?.code === "legal_versions_changed") setAgreements(uncheckedAgreements);
      setError(detail?.code === "legal_versions_changed" ? detail.message
        : "The agreement could not be saved. Refresh to check the current request.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={accept} className="space-y-4 rounded-xl border p-4">
      <h2 className="es-subheading">{invitation ? "Invitation to " + request.barn_name + " for " + request.name
        : "Account agreement for " + request.name}</h2>
      {invitation && request.role && <p>Invited role: {request.role.charAt(0).toUpperCase() + request.role.slice(1).replace(/_/g, " ")}</p>}
      <p>{invitation ? "Review both documents for this invitation. Your rider can then return to their invitation to join the barn."
        : "Review both documents as this rider’s guardian."}</p>
      <AccountAgreements prefix={"guardian-" + id} forRider={request.name} values={agreements}
        onChange={(key, value) => setAgreements(previous => ({ ...previous, [key]: value }))} />
      {error && <p role="alert">{error}</p>}
      <button className="btn-primary" disabled={busy || !agreements.accept_terms || !agreements.accept_privacy}>
        Agree for this rider
      </button>
    </form>
  );
}

export function GuardianAgreementLanding() {
  return <><GuardianAccountAgreements /><Outlet /></>;
}

export default function GuardianAccountAgreements() {
  const { user } = useAuth();
  return user?.id ? <GuardianRequests key={user.id} /> : null;
}

function GuardianRequests() {
  const [requests, setRequests] = useState([]);
  const [error, setError] = useState(false);
  useEffect(() => {
    let active = true;
    api.get("/student-profiles/me/account-agreements").then(({ data }) => {
      if (active) setRequests(data?.requests || []);
    }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, []);
  if (error) return <p role="status">Couldn’t load account agreements for your riders. Refresh to try again.</p>;
  return requests.map(request => <GuardianAgreement key={request.invite_id ? "invite-" + request.invite_id : "consent-" + request.consent_id} request={request}
    onAccepted={accepted => setRequests(rows => rows.filter(row => row !== accepted))} />);
}
