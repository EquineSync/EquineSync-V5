// Owner transparency T3 (founder, 31 Oct 2026 15:21Z): every care note is the owner's to read; what the barn keeps
// from the owner is a staff note, written on the horse's care page. Shown under each care-note input. The staff-note
// link appears only where staff notes are on and this person may write them: their list answers. Any refusal,
// failure or answer that is not a list hides the link (the hint itself always shows); a failure is not remembered,
// so the next form asks again.
import React, { useEffect, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";

const checked = new Map();  // "user|barn|horse" -> Promise<boolean>

export function staffNotesAvailable(horseId, userId, barnId) {
  const key = JSON.stringify([userId, barnId, horseId]);
  if (!checked.has(key)) {
    const forget = () => { checked.delete(key); return false; };
    checked.set(key, Promise.resolve()
      .then(() => api.get(`/horses/${encodeURIComponent(horseId)}/staff-notes`))
      .then((r) => (Array.isArray(r?.data?.items) ? true : forget()), forget));
  }
  return checked.get(key);
}

export function forgetStaffNotesAvailability() {
  checked.clear();
}

// Already on that page (a drawer open over it): only the hash would change, behind the drawer. Reload instead, like
// arriving from any other page; the leave guards still ask about unsaved input first.
export function openStaffNotes(event, reload = () => window.location.reload()) {
  const target = new URL(event.currentTarget.href);
  if (target.pathname !== window.location.pathname || target.search !== window.location.search) return;
  event.preventDefault();
  window.history.replaceState(window.history.state, "", target.pathname + target.search + target.hash);
  reload();
}

export default function OwnerReadsHint({ horseId = null }) {
  const { user } = useAuth() || {};
  const barnId = activeBarn?.get?.() || user?.barn_id || null;
  const [canWriteStaffNote, setCanWriteStaffNote] = useState(false);
  useEffect(() => {
    let live = true;
    setCanWriteStaffNote(false);
    if (horseId && user?.id) staffNotesAvailable(horseId, user.id, barnId).then((ok) => { if (live) setCanWriteStaffNote(ok); });
    return () => { live = false; };
  }, [horseId, user?.id, barnId]);
  return (
    <span className="block text-[11px] text-equine-platinum/55 mt-1" data-testid="owner-reads-hint">
      The horse's owner can read this.
      {canWriteStaffNote && (
        <> <a href={`/horses/${encodeURIComponent(horseId)}?tab=care#staff-notes`} className="underline text-equine-lilac"
              onClick={(event) => openStaffNotes(event)} data-testid="owner-reads-staff-note-link">Keep it from the owner? Write a staff note instead.</a></>
      )}
    </span>
  );
}
