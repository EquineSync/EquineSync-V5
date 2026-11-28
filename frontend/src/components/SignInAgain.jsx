import React from "react";
import { redirectToLoginAfterExpiry } from "../lib/loginReturn";

// FF-01-R006 (R006-1b), the lead (24 Nov 2026): a read the server answers 401 means the sign-in has ended. The widget
// clears what it showed and says one line, true of every 401, with a link to the sign-in page.
// The link loads the sign-in page afresh and keeps the way back, as the app does when a sign-in ends (lib/loginReturn).
// The page load makes the app check the session again, so the sign-in page is shown, not skipped for a session the app
// still holds. The href is the same page, for a browser that does not run the handler.
export default function SignInAgain({ testid }) {
  const signIn = (event) => { event.preventDefault(); redirectToLoginAfterExpiry(); };
  return (
    <div role="status" className="text-equine-inkMuted text-[13px] py-2" data-testid={`${testid}-read-signed-out`}>
      <a href="/login" onClick={signIn} className="underline text-equine-ink inline-flex items-center min-h-[44px]">Sign in again</a> to see this.
    </div>
  );
}
