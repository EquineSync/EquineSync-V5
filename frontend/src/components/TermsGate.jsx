// #1587 PR 5b (IDENTITY_FEATURES=terms_hold): a person with no Terms agreement on record agrees before they continue.
// /auth/me says the hold applies (terms_status.held); every signed-in route guard renders its page through this gate,
// inside BirthdateGate (a date of birth can decide that the account is a child's, which is never held). The agreement
// takes the page's place, with the person's data (download it, sign out everywhere, delete the account) and sign-out
// beside it; /agree and /settings/your-data still open.
// - A page that was already open when the hold was found (it began during the session) stays underneath, hidden by
//   React's Activity (its state kept, its effects paused), so what was typed there is still there after agreeing.
// - Agreeing here, or anywhere else (another tab, another device, the web), lifts the gate once this tab reads the
//   account again: at once after agreeing here, on coming back to the tab otherwise. The work lib/writeQueue.js kept
//   waiting is then sent (resumeAfterTermsHold).
import React, { Activity, useEffect, useRef } from "react";
import { useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import AgreeTerms from "../pages/AgreeTerms";
import { TERMS_HOLD_EVENT, allowedWhileTermsHeld } from "../lib/termsHold";
import { resumeAfterTermsHold } from "../lib/writeQueue";

// While the account read says the person isn't held but a request was refused by the hold (API instances that
// disagree mid-deploy), it is read again at most this often.
export const TERMS_REREAD_INTERVAL_MS = 30_000;

export default function TermsGate({ children }) {
  const { user, refreshMe } = useAuth();
  const { pathname } = useLocation();
  const held = user?.terms_status?.held === true;
  const reading = useRef(false);
  const lastRead = useRef(null);
  const shown = useRef(false);
  const wasHeld = useRef(held);

  const reread = () => {
    if (reading.current || !refreshMe) return;
    reading.current = true;
    lastRead.current = Date.now();
    Promise.resolve(refreshMe()).catch(() => {}).finally(() => { reading.current = false; });
  };

  // The server refused a request because of the hold, on a session that didn't know (it began before the hold, or the
  // account was read before).
  useEffect(() => {
    if (held || !user) return undefined;
    const refused = () => {
      if (lastRead.current !== null && Date.now() - lastRead.current < TERMS_REREAD_INTERVAL_MS) return;
      reread();
    };
    window.addEventListener(TERMS_HOLD_EVENT, refused);
    return () => window.removeEventListener(TERMS_HOLD_EVENT, refused);
  });

  // Held: coming back to the tab reads the account again, in case the person agreed somewhere else.
  useEffect(() => {
    if (!held) return undefined;
    const back = () => { if (document.visibilityState !== "hidden") reread(); };
    window.addEventListener("focus", back);
    document.addEventListener("visibilitychange", back);
    return () => { window.removeEventListener("focus", back); document.removeEventListener("visibilitychange", back); };
  });

  // The hold has lifted: send what it kept waiting.
  useEffect(() => {
    if (wasHeld.current && !held && user) resumeAfterTermsHold();
    wasHeld.current = held;
  }, [held, user]);

  const gated = held && !allowedWhileTermsHeld(pathname);
  if (!gated) shown.current = true;
  const gate = <div data-testid="terms-gate"><AgreeTerms held /></div>;
  if (gated && !shown.current) return gate;       // held from the start: the page was never open
  return (
    <>
      <Activity mode={gated ? "hidden" : "visible"}>{children}</Activity>
      {gated && gate}
    </>
  );
}
