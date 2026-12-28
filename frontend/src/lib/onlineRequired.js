// FF-03-R008 (online sensitive-action boundary): an action that needs a connection is turned off while the browser
// reports none, and says why beside it (components/OnlineRequiredNote.jsx). A press that left while the browser
// reported no connection, with no answer back, was never sent, and says so in place of the page's own failure words.
// A press that left with a connection and lost its answer keeps the page's own words: it may have been done
// (lib/saveOutcome.js, "unconfirmed"). The connection banner says the same for any press (components/ConnectionBanner).
import { useEffect, useState } from "react";
import { browserOffline } from "./saveOutcome";

export const ONLINE_REQUIRED_LABEL = "Online required";
export const ONLINE_REQUIRED = "This needs a connection. It is turned off until you are connected.";
export const NOT_SENT_OFFLINE = "This needs a connection, so it was not sent. Press it again once you are connected.";

// Whether the browser reports a connection, kept current by its online and offline events.
export const useOnline = () => {
  const [online, setOnline] = useState(() => !browserOffline());
  useEffect(() => {
    const update = () => setOnline(!browserOffline());
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    return () => { window.removeEventListener("online", update); window.removeEventListener("offline", update); };
  }, []);
  return online;
};

// A press that left while the browser reported no connection (lib/api.js marks it as it leaves) and got no answer.
export const sentOffline = (err) => Boolean(err) && !err.response && err.code !== "ERR_CANCELED"
  && err.config?._leftOffline === true;

// The words for a failed press: NOT_SENT_OFFLINE for one that was never sent, otherwise the page's own.
export const offlineAware = (err, words) => (sentOffline(err) ? NOT_SENT_OFFLINE : words);
