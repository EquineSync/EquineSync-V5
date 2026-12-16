// #1587 PR 5b (IDENTITY_FEATURES=terms_hold): a person with no Terms agreement on record agrees before they continue.
// /auth/me says the hold applies (terms_status.held); every signed-in route guard renders its page through this gate,
// inside BirthdateGate (a date of birth can decide that the account is a child's, which is never held). The agreement
// takes the page's place, with the person's data (download it, sign out everywhere, delete the account) and sign-out
// beside it; /agree and /settings/your-data still open. Agreeing re-reads the account on this session, so the page
// they were on opens, and lib/writeQueue.js sends what the hold kept waiting.
import React, { useEffect, useRef } from "react";
import { useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import AgreeTerms from "../pages/AgreeTerms";
import { TERMS_HOLD_EVENT, allowedWhileTermsHeld } from "../lib/termsHold";

export default function TermsGate({ children }) {
  const { user, refreshMe } = useAuth();
  const { pathname } = useLocation();
  const held = user?.terms_status?.held === true;
  const reading = useRef(false);

  // The server refused a request because of the hold, on a session that didn't know (it began before the hold, or the
  // account was read before): read the account again, once at a time.
  useEffect(() => {
    if (held || !user || !refreshMe) return undefined;
    const reread = () => {
      if (reading.current) return;
      reading.current = true;
      Promise.resolve(refreshMe()).catch(() => {}).finally(() => { reading.current = false; });
    };
    window.addEventListener(TERMS_HOLD_EVENT, reread);
    return () => window.removeEventListener(TERMS_HOLD_EVENT, reread);
  }, [held, user, refreshMe]);

  if (!held || allowedWhileTermsHeld(pathname)) return children;
  return <div data-testid="terms-gate"><AgreeTerms held /></div>;
}
