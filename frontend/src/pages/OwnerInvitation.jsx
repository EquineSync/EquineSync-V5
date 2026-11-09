// Founder 14b; the lead's six conditions (9 Nov 2026): the owner accepts a barn's invitation, linking its owner record to
// this account. Open to anyone signed in: the server checks the invitation and that this account's verified email is
// the one it was sent to. No plan or subscription is needed.
import React, { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";

export default function OwnerInvitation() {
  const [query] = useSearchParams();
  const token = query.get("token") || "";
  const [state, setState] = useState("ready");
  const [error, setError] = useState("");
  const accept = async () => {
    setState("busy"); setError("");
    try { await api.post("/owner-invitations/accept", { token }); setState("done"); }
    catch (err) {
      setError(err?.response?.data?.detail?.message || "This invitation couldn't be accepted. Ask the barn to send a new one.");
      setState("ready");
    }
  };
  return (
    <main className="max-w-xl mx-auto p-4 space-y-4" data-testid="owner-invitation">
      <h1 className="font-display text-3xl">Your horse at the barn</h1>
      {state === "done"
        ? <div role="status" className="space-y-2" data-testid="owner-invitation-done">
          <p>You're now linked to your owner record. You decide as the horse's owner, including changes the barn asks you to review.</p>
          <Link to="/my-horses" className="underline">Go to my horses</Link>
        </div>
        : <>
          <p className="text-equine-inkMuted">A barn invited you to EquineSync as a horse's owner. Accepting links their owner record to this account, which must use the email address the invitation was sent to.</p>
          {!token && <p role="alert">This link is missing its invitation. Open the link from the email again.</p>}
          {error && <p role="alert" data-testid="owner-invitation-error">{error}</p>}
          <button type="button" className="btn-primary min-h-11" disabled={!token || state === "busy"} onClick={accept} data-testid="owner-invitation-accept">{state === "busy" ? "Accepting…" : "Accept the invitation"}</button>
        </>}
    </main>
  );
}
