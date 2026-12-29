import React from "react";

// Shown beside "Check saved action", only once that check has found no receipt for the held action (useRegisteredEditor).
export default function WithdrawAction({ editor }) {
  if (!editor.pending || !editor.canWithdraw) return null;
  return <button type="button" className="btn-secondary" disabled={editor.busy || editor.locked} onClick={editor.withdraw}>Withdraw This Action</button>;
}
