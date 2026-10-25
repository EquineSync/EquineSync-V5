// FF-39-R011: the web build has no service worker, so a signed-in page keeps
// working offline only while it stays open. Say so plainly when the browser
// reports no connection, with the count of field work waiting on this device.
import React, { useEffect, useState } from "react";
import { WifiOff } from "lucide-react";
import { subscribe } from "../lib/writeQueue";
import { isNativeShell } from "../lib/nativeShell";

const online = () => typeof navigator === "undefined" || navigator.onLine !== false;

export default function ConnectionBanner() {
  const [connected, setConnected] = useState(online);
  const [waiting, setWaiting] = useState(0);
  useEffect(() => {
    const update = () => setConnected(online());
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    const unsubscribe = subscribe((items) => setWaiting(items.filter((x) => x.state === "queued" || x.state === "syncing").length));
    return () => { window.removeEventListener("online", update); window.removeEventListener("offline", update); unsubscribe(); };
  }, []);
  // The live region stays mounted so a screen reader announces the change.
  // Native shells load the bundled app from the device, so only the web
  // build needs a connection to reload.
  return (
    <div role="status" data-testid="connection-status">
      {!connected && (
        <div data-testid="connection-banner"
             className="flex items-start gap-2 px-5 lg:px-10 py-2 text-[12.5px] border-b border-equine-amber/40 bg-equine-amber/10 text-equine-amber">
          <WifiOff className="w-4 h-4 mt-0.5 shrink-0" aria-hidden="true" />
          <span>
            You are offline. Field work you save here waits on this device
            {waiting > 0 ? ` (${waiting} waiting to sync)` : ""} and is sent when the connection returns.
            {isNativeShell() ? "" : " Keep this page open: reloading or opening another page needs a connection."}
          </span>
        </div>
      )}
    </div>
  );
}
