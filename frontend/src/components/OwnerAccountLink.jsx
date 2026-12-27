// Founder 14b; the lead's six conditions (9 Nov 2026): barn management invites an owner record's owner to EquineSync,
// sees whom the record is linked to, and can undo it. Behind the server's owner_invitations switch: while it is off the
// server answers 404 and this shows nothing.
import React, { useCallback, useEffect, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { inviteLimitWords } from "../lib/sendAgainAfter";

const message = (err, fallback) => inviteLimitWords(err)   // R1: the daily invitation limit, with its time
  || err?.response?.data?.detail?.message
  || (typeof err?.response?.data?.detail === "string" ? err.response.data.detail : fallback);

export default function OwnerAccountLink({ ownerId }) {
  const [link, setLink] = useState(undefined);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const load = useCallback(() => api.get(`/owners/${encodeURIComponent(ownerId)}/link`)
    .then((r) => setLink(r.data)).catch(() => setLink(null)), [ownerId]);
  useEffect(() => { load(); }, [load]);
  if (!link) return null;
  const act = async (path, done) => {
    setBusy(true); setError(""); setNote("");
    try { const r = await api.post(`/owners/${encodeURIComponent(ownerId)}/${path}`); setNote(done(r?.data || {})); await load(); }
    catch (err) { setError(message(err, "That didn't work. Try again.")); }
    finally { setBusy(false); }
  };
  const elsewhere = !link.linked_user_id && (link.other_links || []).length > 0;
  const sentNote = (d) => (["sent", "dev_logged"].includes(d.sent)
    ? "Invitation sent."
    : d.sent === "unknown"   // R1: the provider may have taken it; a new invitation would end this link
      ? "The invitation was made, but we couldn't confirm the email went. Ask the owner whether it arrived before sending a new one."
      : "The invitation was made, but the email didn't send. Send a new invitation to try again.");
  return (
    <div className="mt-3 pt-3 border-t border-equine-hairline text-sm space-y-1" data-testid={`owner-account-${ownerId}`}>
      {link.linked_user_id
        ? <p data-testid={`owner-account-linked-${ownerId}`}>Linked to {link.linked_name || "an EquineSync account"}{link.linked_email ? ` (${link.linked_email})` : ""}{link.linked_at ? ` since ${fmtDate(link.linked_at)}` : ""}. They decide as this horse's owner.</p>
        : elsewhere
          ? <p className="text-equine-inkMuted" data-testid={`owner-account-elsewhere-${ownerId}`}>Linked to an EquineSync account another way, not by invitation. That link can't be changed here.</p>
        : link.invitation
          ? <p className="text-equine-inkMuted" data-testid={`owner-account-invited-${ownerId}`}>Invitation sent to {link.invitation.email}; {link.invitation.awaiting_guardian === true
            // Founder, 24 Dec 2026 (guardian_first_joins): the owner is a minor whose accept waits for a parent or guardian.
            ? <span data-testid={`owner-account-awaiting-guardian-${ownerId}`}>it's waiting for the owner's parent or guardian to agree. It expires {fmtDate(link.invitation.expires_at)}.</span>
            : <>it expires {fmtDate(link.invitation.expires_at)}.</>}</p>
          : link.invitation_declined_at
            ? <p className="text-equine-inkMuted" data-testid={`owner-account-declined-${ownerId}`}>Not linked to an EquineSync account. The last invitation was declined on {fmtDate(link.invitation_declined_at)}.</p>
          : <p className="text-equine-inkMuted">Not linked to an EquineSync account.</p>}
      <div className="flex gap-2 flex-wrap">
        {elsewhere ? null : link.linked_user_id
          ? <button type="button" className="btn-secondary min-h-11" disabled={busy} onClick={() => act("unlink", (d) => d.message || "Link removed.")} data-testid={`owner-account-unlink-${ownerId}`}>Undo link</button>
          : <button type="button" className="btn-secondary min-h-11" disabled={busy} onClick={() => act("invitations", sentNote)} data-testid={`owner-account-invite-${ownerId}`}>{link.invitation ? "Send a new invitation" : "Invite to EquineSync"}</button>}
      </div>
      {note && <p role="status" className="text-equine-inkMuted">{note}</p>}
      {error && <p role="alert" data-testid={`owner-account-error-${ownerId}`}>{error}</p>}
    </div>
  );
}
