import React from "react";
import { RecoveryStatus } from "../../context/InputRecoveryContext";
import WithdrawAction from "../WithdrawAction";

export default function OperationalRecoveryStatus({ editor }) {
  return <div className="space-y-2 mb-4" data-testid="operational-recovery-status">
    <RecoveryStatus recovery={editor.recovery} />
    {editor.locked && <p role="status">Sign in again and reopen this form to continue.</p>}
    {editor.error && <p role="alert" className="text-sm text-equine-clay">{editor.error}</p>}
    {editor.pending && <div className="text-sm space-y-2">
      <p>The outcome of this action needs confirmation. Your input is held; checking does not submit it again.</p>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={editor.check}>Check Action Receipt</button>
        <WithdrawAction editor={editor} />
      </div>
    </div>}
  </div>;
}
