import { useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { listenForGmailReturn } from "../native/gmailSignIn";
import { INBOX_CALLBACK } from "../lib/inboxGmail";

// FF-05-R009: in the iOS app, Google returns to the app through its URL scheme;
// this hands the returned code and state to the same callback page the website
// uses, which completes the sign-in once and clears them. Renders nothing; a
// no-op outside the native shell.
export default function NativeGmailReturn() {
  const navigate = useNavigate();
  useEffect(() => {
    let stop = () => {};
    let live = true;
    listenForGmailReturn(({ code, state, error }) => {
      const params = new URLSearchParams();
      if (code) params.set("code", code);
      if (state) params.set("state", state);
      if (error) params.set("error", error);
      navigate(`${INBOX_CALLBACK}?${params.toString()}`, { replace: true });
    }).then((fn) => { if (live) stop = fn; else fn(); })
      .catch(() => { /* no return listener in this build (plugin not synced): nothing to hand over */ });
    return () => { live = false; stop(); };
  }, [navigate]);
  return null;
}
