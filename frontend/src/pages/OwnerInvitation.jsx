// Founder 14b; the lead's six conditions (9 Nov 2026): the owner accepts a barn's invitation, linking its owner record to
// this account. Open to anyone signed in: the server checks the invitation and that this account's verified email is
// the one it was sent to. No plan or subscription is needed.
import React, { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { activateBarnContext } from "../components/BarnSwitcher";

export default function OwnerInvitation() {
  const [query] = useSearchParams();
  const token = query.get("token") || "";
  const [state, setState] = useState("ready");
  const [error, setError] = useState("");
  const [joined, setJoined] = useState(null);
  const auth = useAuth();
  const accept = async () => {
    setState("busy"); setError("");
    try {
      const r = await api.post("/owner-invitations/accept", { token });
      setJoined(r?.data || {});
      // Accepting can add this account to the barn (the lead, 9 Nov): reload who is signed in so the barn shows.
      try { await auth?.refreshMe?.(); } catch { /* the link stands; the next sign-in shows the barn */ }
      setState("done");
    }
    catch (err) {
      const detail = err?.response?.data?.detail;
      // Founder, 24 Dec 2026 (guardian_first_joins): a minor's accept waits for a parent or guardian. An older page
      // shows the same sentence as a refusal.
      if (detail?.code === "awaiting_guardian") { setError(detail.message); setState("waiting"); return; }
      setError(detail?.message || "This invitation couldn't be accepted. Ask the barn to send a new one.");
      setState("ready");
    }
  };
  return (
    <main className="max-w-xl mx-auto p-4 space-y-4" data-testid="owner-invitation">
      <h1 className="font-display text-3xl">Your Horse at the Barn</h1>
      {state === "waiting"
        ? <div role="status" className="space-y-2" data-testid="owner-invitation-awaiting-guardian">
          <p>{error}</p>
          <Link to="/" className="underline">Go to EquineSync</Link>
        </div>
        : state === "done"
        ? <div role="status" className="space-y-2" data-testid="owner-invitation-done">
          <p>You're now linked to your owner record{joined?.barn_name ? ` at ${joined.barn_name}` : ""}. You decide as the horse's owner, including changes the barn asks you to review.</p>
          {joined?.home_barn === false && joined?.barn_id
            ? <button type="button" className="btn-primary min-h-11" onClick={() => activateBarnContext(joined.barn_id, "/my-horses")} data-testid="owner-invitation-open-barn">Open {joined.barn_name || "the Barn"}</button>
            : <Link to="/my-horses" className="underline">Go to My Horses</Link>}
        </div>
        : <>
          <p className="text-equine-inkMuted">A barn invited you to EquineSync as a horse's owner. Accepting links their owner record to this account, which must use the email address the invitation was sent to.</p>
          {!token && <p role="alert">This link is missing its invitation. Open the link from the email again.</p>}
          {error && <p role="alert" data-testid="owner-invitation-error">{error}</p>}
          <button type="button" className="btn-primary min-h-11" disabled={!token || state === "busy"} onClick={accept} data-testid="owner-invitation-accept">{state === "busy" ? "Accepting…" : "Accept the Invitation"}</button>
        </>}
    </main>
  );
}
