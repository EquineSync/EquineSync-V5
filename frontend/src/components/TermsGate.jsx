// #1587 PR 5b (IDENTITY_FEATURES=terms_hold): a person with no Terms agreement on record agrees before they continue.
// /auth/me says the hold applies (terms_status.held); every signed-in route guard renders its page through this gate,
// inside BirthdateGate (a date of birth can decide that the account is a child's, which is never held). The agreement
// takes the page's place, as the birthdate step does, with the person's data (download it, sign out everywhere,
// delete the account), sign-out and, for a paid plan, a control to manage or cancel it beside it; /agree and
// /settings/your-data still open.
// - Agreeing here lifts the gate at once, whether or not reading the account again succeeds: the server has recorded it.
// - Agreeing anywhere else (another tab, another device, the web) lifts it once this tab reads the account again, which
//   it does when the person comes back to the tab.
// - Whenever the account reads as not held while the hold is on, the work lib/writeQueue.js kept waiting is sent
//   (resumeAfterTermsHold): after agreeing, and when an updated app opens on an account agreed elsewhere.
import React, { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import AgreeTerms from "../pages/AgreeTerms";
import { TERMS_HOLD_EVENT, allowedWhileTermsHeld } from "../lib/termsHold";
import { resumeAfterTermsHold } from "../lib/writeQueue";

// While the account read says the person isn't held but a request was refused by the hold (API instances that
// disagree mid-deploy), it is read again at most this often.
export const TERMS_REREAD_INTERVAL_MS = 30_000;
// A read that hasn't answered by then is given up, so a later one can start.
export const TERMS_REREAD_GIVE_UP_MS = 20_000;

export default function TermsGate({ children }) {
  const { user, refreshMe } = useAuth();
  const { pathname } = useLocation();
  const [agreedFor, setAgreedFor] = useState(null);
  const reported = user?.terms_status?.held;                 // true, false, or absent with the hold switch off
  const agreedHere = Boolean(user?.id) && agreedFor === user.id;
  const held = reported === true && !agreedHere;
  const released = reported === false || (reported === true && agreedHere);
  const reading = useRef(null);
  const lastRead = useRef(null);

  const reread = () => {
    if (reading.current || !refreshMe) return;
    const mine = {};
    reading.current = mine;
    lastRead.current = Date.now();
    const letGo = () => { if (reading.current === mine) reading.current = null; };
    const giveUp = setTimeout(letGo, TERMS_REREAD_GIVE_UP_MS);
    Promise.resolve(refreshMe()).catch(() => {}).finally(() => { clearTimeout(giveUp); letGo(); });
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

  // Not held while the hold is on: send what it kept waiting.
  useEffect(() => {
    if (released) resumeAfterTermsHold();
  }, [released, user?.id]);

  if (!held || allowedWhileTermsHeld(pathname)) return children;
  return <div data-testid="terms-gate"><AgreeTerms held onAgreed={() => setAgreedFor(user.id)} /></div>;
}
