// Onboarding completion: the panel shown once setup is complete. One of the
// two surfaces Stead may appear on (FD-2026-09-20-29); it stays a plain
// panel while anything is loading, failed, or a readiness blocker is open.
import React from "react";
import { Card } from "../Primitives";
import Stead from "../stead/Stead";
import useWriteQueueStatus from "../../hooks/useWriteQueueStatus";

export default function SetupCompletePanel({ progress, loadError = false, blockers = [] }) {
  const writes = useWriteQueueStatus();
  if (!progress?.completed) return null;
  // A blockers value that is not a list is unknown, not "none" (FF-47-R001).
  const state = { loaded: !loadError, error: loadError, warning: Array.isArray(blockers) ? blockers.length : NaN,
    unsentWrites: writes.unsent, failedWrite: writes.failed, heldWrites: writes.held };
  return (
    <Card hover={false} className="mb-6" data-testid="onboarding-complete-panel">
      <div className="flex items-center gap-4">
        <Stead surface="onboarding_completion" route="/onboarding" state={state} />
        <div>
          <div className="label-eyebrow">Setup</div>
          <div className="font-display text-2xl text-equine-ivory">Setup complete</div>
          <div className="text-[13px] text-equine-platinum/65 mt-1">Your barn is live. You can still revisit any step below.</div>
          <div className="text-[12px] text-equine-platinum/50 mt-1" data-testid="onboarding-complete-scope">
            Setup covers your barn&apos;s records. Provider connections, care routines and AI features are set up separately.
          </div>
        </div>
      </div>
    </Card>
  );
}
