import { useRef, useState } from "react";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { activeBarn, api, sessionIdentity } from "../lib/api";

const messages = {
  sending: "Withdrawing request…",
  checking: "Checking withdrawal status…",
  confirmed: "Withdrawal confirmed in history.",
  pending: "This request is still pending.",
  changed: "This request changed. Review its current status in history.",
  conflict: "The withdrawal was declined because the request changed. Review the refreshed history.",
  refused: "Withdrawal is unavailable.",
  uncertain: "The withdrawal response was lost. Check its status in history.",
  unavailable: "Withdrawal status is unavailable.",
  renewed: "Your sign-in was renewed and the request was not withdrawn. Select Withdraw request again.",
};

export default function useOwnerRequestWithdrawal(path, load) {
  const { capture, locked, requestConfig } = useOperationalContext();
  const [version] = useState(() => sessionIdentity.version());
  const [action, setAction] = useState(null);
  const busy = useRef(false);

  function sameIssuer() {
    const identity = sessionIdentity.get();
    return !locked && Boolean(requestConfig._expectedUser) && Boolean(requestConfig._expectedBarn)
      && identity?.userId === requestConfig._expectedUser
      && (activeBarn.get() || identity?.barnId) === requestConfig._expectedBarn
      && sessionIdentity.version() === version && sessionIdentity.credentialsCurrent();
  }

  async function check(id, current, conflict = false) {
    setAction({ id, state: "checking" });
    const rows = await load();
    if (!current() || !sameIssuer()) return;
    const row = rows?.find(item => item.id === id && item.ownRequest);
    let state = "unavailable";
    if (row) {
      if (conflict) state = "conflict";
      else if (row.status === "withdrawn") state = "confirmed";
      else if (row.status === "pending") state = "pending";
      else state = "changed";
    }
    setAction({ id, state, conflict });
  }

  const needsCheck = action?.state === "uncertain" || action?.state === "unavailable";
  function canWithdraw(row) {
    if (!sameIssuer() || !row.ownRequest || row.status !== "pending" || needsCheck) return false;
    return !["sending", "checking"].includes(action?.state)
      && !(action?.state === "refused" && action.id === row.id);
  }

  async function withdraw(row) {
    const current = capture();
    if (busy.current || !current() || !canWithdraw(row)) return;
    busy.current = true;
    setAction({ id: row.id, state: "sending" });
    try {
      try {
        // Withdrawing is a single explicit write: after a 401 the client renews the session but does not send it again.
        await api.post(`${path}/${encodeURIComponent(row.id)}/withdraw`, null, {
          ...requestConfig, _expectedSessionVersion: version, _renewOnly: true,
        });
      } catch (error) {
        if (!current() || !sameIssuer()) return;
        const status = error?.response?.status;
        if (error?.renewed) setAction({ id: row.id, state: "renewed" });   // nothing was written: the same press withdraws it
        else if (status === 409) await check(row.id, current, true);
        else setAction({ id: row.id, state: [401, 403, 404].includes(status) ? "refused" : "uncertain" });
        return;
      }
      if (current() && sameIssuer()) await check(row.id, current);
    } finally {
      busy.current = false;
    }
  }

  async function refresh() {
    const current = capture();
    if (!needsCheck || busy.current || !current() || !sameIssuer()) return;
    busy.current = true;
    try { await check(action.id, current, action.conflict); }
    finally { busy.current = false; }
  }

  // A new value each time a withdrawal comes back renewed, so its screen can give the row's button the keyboard again.
  const renewed = action?.state === "renewed" && sameIssuer() ? action : null;
  return { canWithdraw, withdraw, refresh, needsCheck, renewed,
    message: action && sameIssuer() ? messages[action.state] : null };
}
