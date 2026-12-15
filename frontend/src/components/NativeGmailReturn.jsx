import { useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { listenForGmailReturn } from "../native/gmailSignIn";
import { INBOX_CALLBACK, takeGmailFinisher } from "../lib/inboxGmail";

// FF-05-R009: in the iOS app, Google returns to the app through its URL scheme;
// this hands the returned code and state to the same callback page the website
// uses, which completes the sign-in once and clears them. Renders nothing; a
// no-op outside the native shell.
// FF-05-R005: a sign-in started on a page that is still on screen (Setup's migration
// guide) is finished by that page instead, with no route change (lib/inboxGmail.js).
export default function NativeGmailReturn() {
  const navigate = useNavigate();
  // useNavigate returns a new function on every route change; the native listener is
  // registered once and always calls the latest one.
  const navigateRef = useRef(navigate);
  navigateRef.current = navigate;
  useEffect(() => {
    let stop = () => {};
    let live = true;
    listenForGmailReturn((back) => {
      const finishHere = takeGmailFinisher();
      if (finishHere) { finishHere(back); return; }
      const { code, state, error } = back;
      const params = new URLSearchParams();
      if (code) params.set("code", code);
      if (state) params.set("state", state);
      if (error) params.set("error", error);
      navigateRef.current(`${INBOX_CALLBACK}?${params.toString()}`, { replace: true });
    }).then((fn) => { if (live) stop = fn; else fn(); })
      .catch(() => { /* no return listener in this build (plugin not synced): nothing to hand over */ });
    return () => { live = false; stop(); };
  }, []);
  return null;
}
