// Onboarding completion: the panel shown once setup is complete. One of the
// two surfaces Stead may appear on (FD-2026-09-20-29); it stays a plain
// panel while anything is loading, failed, or a readiness blocker is open.
import React from "react";
import { Card } from "../Primitives";
import Stead from "../stead/Stead";

export default function SetupCompletePanel({ progress, loadError = false, blockers = [] }) {
  if (!progress?.completed) return null;
  const state = { loaded: !loadError, error: loadError, warning: blockers.length };
  return (
    <Card hover={false} className="mb-6" data-testid="onboarding-complete-panel">
      <div className="flex items-center gap-4">
        <Stead surface="onboarding_completion" route="/onboarding" state={state} />
        <div>
          <div className="label-eyebrow">Setup</div>
          <div className="font-display text-2xl text-equine-ivory">Setup complete</div>
          <div className="text-[13px] text-equine-platinum/65 mt-1">Your barn is live. You can still revisit any step below.</div>
        </div>
      </div>
    </Card>
  );
}
