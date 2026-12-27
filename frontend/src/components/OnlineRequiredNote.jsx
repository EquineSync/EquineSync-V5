// FF-03-R008: why an action beside it is turned off while the browser reports no connection (lib/onlineRequired.js).
import React from "react";
import { WifiOff } from "lucide-react";
import { ONLINE_REQUIRED, ONLINE_REQUIRED_LABEL } from "../lib/onlineRequired";

export default function OnlineRequiredNote({ testId = "online-required", className = "" }) {
  return (
    <div role="status" data-testid={testId}
         className={`flex items-start gap-2 rounded-lg border border-equine-amber/40 bg-equine-amber/5 p-3 text-sm text-equine-ink ${className}`}>
      <WifiOff className="w-4 h-4 mt-0.5 shrink-0" aria-hidden="true" />
      <div>
        <div className="font-medium">{ONLINE_REQUIRED_LABEL}</div>
        <div>{ONLINE_REQUIRED}</div>
      </div>
    </div>
  );
}
