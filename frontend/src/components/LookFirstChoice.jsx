// The color choice at first sign-in (founder, 17 Dec 2026). /auth/me sets choose_look while the account has no choice.
// Picking one shows it in the app behind at once (onTry); it is kept only when the person presses the button. Escape
// saves nothing, and the choice is offered again on the next visit. One visit asks each person once, though the shell
// is built again whenever they come back from a page outside it.
import React, { useEffect, useRef, useState } from "react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { LOOKS, lookFor } from "../lib/looks";
import { Dialog, DialogDescription, DialogOverlay, DialogPortal, DialogTitle } from "./ui/dialog";
import LookOptions from "./LookOptions";

const askedKey = (id) => `look-asked:${id}`;
const askedThisVisit = (id) => { try { return sessionStorage.getItem(askedKey(id)) === "1"; } catch { return false; } };
const rememberAsked = (id) => { try { sessionStorage.setItem(askedKey(id), "1"); } catch { /* it is asked again */ } };

// Nothing is put over these pages; the next one offers the choice. Somebody's first time in the app can be a tap on an
// emergency notification, and a new owner comes back from paying to the page that says it worked.
export const holdsLookChoice = (pathname) =>
  /^\/(incidents|emergency-contacts|emergency-workflows|care\/help|billing\/success)(\/|$)/.test(pathname);

export default function LookFirstChoice({ onTry }) {
  const { user, refreshMe } = useAuth();
  const [picked, setPicked] = useState(() => lookFor(user));
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(null);
  const [closed, setClosed] = useState(() => askedThisVisit(user.id));
  // Left unsaved, the app goes back to the look on the account. A saved one stays, even if the account could not be read
  // again; the shell lets go of it when the account next answers with a choice.
  const saved = useRef(false);
  useEffect(() => () => { if (!saved.current) onTry(null); }, [onTry]);

  const pick = (look) => {
    if (saving) return;
    setPicked(look.id); onTry(look.id);
  };
  const close = () => {
    if (!saved.current) onTry(null);
    rememberAsked(user.id); setClosed(true);
  };
  const save = async () => {
    if (saving) return;
    setSaving(true); setFailed(null);
    try {
      await api.put("/account/look", { look: picked }, { timeout: 15000 });   // a stalled save says so, with a way out
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setFailed(typeof detail === "string" ? detail : "Your colors were not saved. Try again.");
      setSaving(false);
      return;
    }
    saved.current = true;
    onTry(picked);
    close();       // saved: a slow read of the account does not hold the person here
    refreshMe();
  };

  if (closed) return null;
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !saving) close(); }}>
      <DialogPortal>
        <DialogOverlay className="bg-black/30" />
        <DialogPrimitive.Content data-testid="look-first-choice" onInteractOutside={(event) => event.preventDefault()}
          className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-2xl max-h-[90dvh] overflow-y-auto -translate-x-1/2 -translate-y-1/2 rounded-2xl border border-equine-hairline bg-equine-surface p-6 shadow-lg">
          <DialogTitle className="font-display text-2xl font-normal tracking-normal leading-snug text-equine-ink">Choose Your Colors</DialogTitle>
          <DialogDescription className="text-[15px] text-equine-inkMuted mt-2">
            Pick the look you like best for your app. You can change it any time in Settings.
          </DialogDescription>
          <LookOptions name="first-look" value={picked} busy={saving} onChoose={pick} className="mt-5" />
          <p role="alert" className="text-sm text-equine-clay mt-3">{failed}</p>
          <div className="flex flex-wrap justify-end gap-3 mt-3">
            {failed && <button type="button" className="btn-secondary min-h-[44px]" onClick={close} disabled={saving}>Not Now</button>}
            <button type="button" className="btn-primary min-h-[44px]" onClick={save} aria-disabled={saving} data-testid="look-first-save">
              {saving ? "Saving…" : `Use ${LOOKS.find((look) => look.id === picked).name}`}
            </button>
          </div>
        </DialogPrimitive.Content>
      </DialogPortal>
    </Dialog>
  );
}
