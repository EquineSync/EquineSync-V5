// Owner transparency T3 (founder, 31 Oct 2026 15:21Z): every care note is the owner's to read; what the barn keeps
// from the owner is a staff note, written on the horse's care page. Shown under each care-note input. The staff-note
// link appears only where staff notes are on and this person may write them: their list answers. Any refusal,
// failure or answer that is not a list hides the link (the hint itself always shows); a failure is not remembered,
// so the next form asks again.
import React, { useEffect, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";
import { toast } from "sonner";
import { requestRecoveryLeave, sealRecovery } from "../lib/recoveryLifecycle";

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

// Already on that page (a drawer open over it): only the hash would change, behind the drawer. Reload instead, through
// the app's own leave guard as a barn switch does, so unsaved input is asked about first (iOS shows no unload prompt)
// and the URL changes only once the leave is confirmed. A modified click keeps its browser meaning (a new tab).
export function openStaffNotes(event, reload = () => window.location.reload()) {
  if (event.defaultPrevented || event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return undefined;
  const target = new URL(event.currentTarget.href);
  if (target.pathname !== window.location.pathname || target.search !== window.location.search) return undefined;
  event.preventDefault();
  return requestRecoveryLeave(async () => {
    if (!await sealRecovery()) throw new Error("Private recovery needs attention before leaving this page.");
    window.history.replaceState(window.history.state, "", target.pathname + target.search + target.hash);
    reload();
    return true;
  });
}

// G-067: a note on a task for several horses was typed once for all of them, so an owner reads it only where they may
// read every horse on the task (core/task_event_scope); anyone else is told there is a note.
export const SEVERAL_HORSES = "An owner can read this only if every horse on the task is theirs.";

export default function OwnerReadsHint({ horseId = null, horseCount = 1 }) {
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
    <span className="block text-sm text-equine-inkMuted mt-1" data-testid="owner-reads-hint">
      {horseCount > 1 ? SEVERAL_HORSES : "The horse's owner can read this."}
      {canWriteStaffNote && (
        <> <a href={`/horses/${encodeURIComponent(horseId)}?tab=care#staff-notes`} className="underline text-equine-deepIce"
              onClick={(event) => {
                // A leave that could not seal private input stays here and says so (the dialog shows it when one is open).
                openStaffNotes(event)?.catch?.((failure) => toast.error(failure?.message || "Could not leave this page."));
              }} data-testid="owner-reads-staff-note-link">Keep it from the owner? Write a staff note instead.</a></>
      )}
    </span>
  );
}
