import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { INBOX_HOME, inboxCapabilities } from "../lib/inboxGmail";

// FF-05-R009: a link to Gmail import, shown only where the server says the feature is available.
export default function InboxGmailEntry() {
  const [available, setAvailable] = useState(false);
  useEffect(() => {
    let live = true;
    inboxCapabilities().then((caps) => { if (live) setAvailable(Boolean(caps?.available && caps?.can_connect)); });
    return () => { live = false; };
  }, []);
  if (!available) return null;
  return <p className="mb-4"><Link className="underline" to={INBOX_HOME}>Import from Gmail</Link> (read-only; you choose each email)</p>;
}
