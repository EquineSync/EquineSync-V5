// FF-39-R011: the web build has no service worker, so a signed-in page keeps
// working offline only while it stays open. Say so plainly when the browser
// reports no connection, with the count of field work waiting on this device.
// FF-39-R004: only task completions, daily checks and incident reports wait
// (lib/writeQueue.js). Anything else pressed without a connection is not sent,
// and lib/saveOutcome.js says so here: not sent, or (when the connection
// dropped while it was out) not confirmed. The notice stays once the
// connection returns, until it is dismissed or a later press is answered.
import React, { useEffect, useState } from "react";
import { WifiOff } from "lucide-react";
import { subscribe } from "../lib/writeQueue";
import { isNativeShell } from "../lib/nativeShell";
import { SAVE_OUTCOME_EVENT } from "../lib/saveOutcome";

const online = () => typeof navigator === "undefined" || navigator.onLine !== false;

const NOTICE = {
  unsent: {
    offline: "The last thing you pressed needs a connection, so it was not sent. Press it again once you are connected.",
    online: "You are connected again. The last thing you pressed while offline was not sent: press it again.",
  },
  unconfirmed: {
    offline: "The connection dropped before the last thing you pressed was confirmed. It may have been saved: check before you press it again.",
    online: "You are connected again. The last thing you pressed was not confirmed before the connection dropped. It may have been saved: check before you press it again.",
  },
};

export default function ConnectionBanner() {
  const [connected, setConnected] = useState(online);
  const [waiting, setWaiting] = useState(0);
  const [last, setLast] = useState(null);
  useEffect(() => {
    const update = () => setConnected(online());
    const outcome = (event) => setLast(NOTICE[event.detail] ? event.detail : null);
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    window.addEventListener(SAVE_OUTCOME_EVENT, outcome);
    const unsubscribe = subscribe((items) => setWaiting(items.filter((x) => x.state === "queued" || x.state === "syncing").length));
    return () => {
      window.removeEventListener("online", update); window.removeEventListener("offline", update);
      window.removeEventListener(SAVE_OUTCOME_EVENT, outcome); unsubscribe();
    };
  }, []);
  const notice = last && NOTICE[last][connected ? "online" : "offline"];
  // The live region stays mounted so a screen reader announces the change.
  // Native shells load the bundled app from the device, so only the web
  // build needs a connection to reload.
  return (
    <div role="status" data-testid="connection-status">
      {(!connected || notice) && (
        <div data-testid="connection-banner"
             className="flex items-start gap-2 px-5 lg:px-10 py-2 text-sm border-b border-equine-amber/40 bg-equine-amber/10 text-equine-clay">
          <WifiOff className="w-4 h-4 mt-0.5 shrink-0" aria-hidden="true" />
          <div className="flex-1 space-y-1">
            {!connected && (
              <p>
                You are offline. Task completions and skips, daily checks and incident reports you save here wait on this device
                {waiting > 0 ? ` (${waiting} waiting to sync)` : ""} and are sent when the connection returns. Anything else needs a connection.
                {isNativeShell() ? "" : " Keep this page open: reloading or opening another page needs a connection."}
              </p>
            )}
            {notice && <p data-testid="connection-last-press" data-outcome={last}>{notice}</p>}
          </div>
          {notice && connected && (
            <button type="button" onClick={() => setLast(null)} data-testid="connection-last-press-dismiss"
                    className="shrink-0 min-h-[44px] px-3 text-sm underline">
              OK
            </button>
          )}
        </div>
      )}
    </div>
  );
}
