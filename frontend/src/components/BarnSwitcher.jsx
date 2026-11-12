// FD-2026-10-05-50: one sign-in, several barns. Shown only to a person who
// belongs to more than one. Choosing a barn reloads the app in it; the server
// checks the membership on every request.
import React, { useState } from "react";
import { activeBarn } from "../lib/api";
import { requestRecoveryLeave, sealRecovery } from "../lib/recoveryLifecycle";

const label = (v) => String(v || "").replace(/_/g, " ");

// /auth/me includes only the home context and active facility memberships.
// Never synthesize choices from roles or the account-context planning layer.
export const eligibleBarnContexts = (user) => {
  const seen = new Set();
  return (Array.isArray(user?.barns) ? user.barns : []).filter((barn) => {
    if (!barn?.barn_id || !barn.role || seen.has(barn.barn_id)) return false;
    if (barn.membership_status && barn.membership_status !== "active") return false;
    seen.add(barn.barn_id);
    return true;
  });
};

// Only a path on this site: a stored link reaches a full page load here, which unlike the router would run or leave.
// A tab or newline is refused too: browsers strip them first, so "/<tab>/host" would become "//host".
const sitePath = (path) => (typeof path === "string" && /^\/(?![/\\])/.test(path) && !/[\t\n\r]/.test(path) ? path : "/dashboard");

export const activateBarnContext = (barnId, path = "/dashboard") => requestRecoveryLeave(async () => {
  if (!await sealRecovery()) throw new Error("Private recovery needs attention before changing workspaces.");
  activeBarn.set(barnId);
  window.location.assign(sitePath(path));
  return true;
});

export default function BarnSwitcher({ user }) {
  const [error, setError] = useState(null);
  const barns = eligibleBarnContexts(user);
  if (barns.length < 2) return null;
  const current = barns.find((b) => b.active) || barns.find((b) => b.home);
  const choose = async (barnId) => {
    const target = barns.find((b) => b.barn_id === barnId);
    if (!target || target.active) return;
    // The home barn is stored too: the server treats it as "no switch", and
    // the stored choice is what lets a platform admin land in the barn's
    // role dashboard instead of the platform one (lib/roleLanding).
    setError(null);
    try { await activateBarnContext(target.barn_id); }
    catch { setError("Your unfinished work needs attention before switching workspaces."); }
  };
  return (
    <label className="block px-3 pb-2" data-testid="barn-switcher">
      <div className="text-[9.5px] uppercase tracking-[0.22em] text-equine-lavender/70 mb-1">Working in</div>
      <select value={current?.barn_id || ""} onChange={(e) => choose(e.target.value)} data-testid="barn-switcher-select"
        className="w-full bg-white/[0.06] border border-white/[0.12] rounded-lg px-2.5 py-2 text-[13px] text-white min-h-[40px]">
        {barns.map((b) => (
          <option key={b.barn_id} value={b.barn_id} className="text-equine-ink">
            {(b.name || "Barn")} · {label(b.role)}
          </option>
        ))}
      </select>
      {error && <div role="alert" className="text-sm text-white mt-2">{error}</div>}
    </label>
  );
}
