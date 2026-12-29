// G1 A11 (V5F-014): "sign out everywhere" on the existing logout-all API.
// The server ends every other session on its next request (A12); this
// device is signed out locally right after.
//
// FF-39-R009: the signed-in devices, and Report Lost for one of them. A report signs the person out everywhere, as
// above, and asks that device to clear what the app keeps on it when it next connects (lib/deviceClear.js). Each
// lost device then reads as waiting, with a copy that may remain, until the device itself confirms it has cleared.
// Nothing here claims a device was erased: a device that never connects again is never cleared.
import React, { useEffect, useState } from "react";
import { LogOut } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate, fmtDateTime, tokens } from "../lib/api";
import { askForCodeAtNextSignIn, tokenHint } from "../lib/deviceClear";
import { useAuth } from "../context/AuthContext";
import { Card } from "./Primitives";

const body = "text-equine-inkMuted text-[15px]";
const detail = "text-equine-inkMuted text-sm";
const RECENT_SIGN_IN_REQUIRED = "recent_sign_in_required";
const SIGN_IN_AGAIN = "Sign in again to report a device lost.";

const clearingWords = (request) => (request.state === "cleared"
  ? `Cleared ${fmtDateTime(request.cleared_at)}: the device confirmed it.`
  : `Reported lost ${fmtDateTime(request.requested_at)}. Not cleared yet: until it next connects, a copy of what EquineSync kept on it may remain.`);

// FF-03-R003 (IDENTITY_FEATURES=session_details): when and how a device signed in, and when it signs out if it isn't
// used, from what the server serves. The first factor, then the second; one the server doesn't name adds nothing.
const FIRST_FACTOR_WORDS = { pwd: " with a password", google: " with Google" };
const SECOND_FACTOR_WORDS = { otp: " and a code", recovery: " and a recovery code", device: ", on a remembered device" };
export const deviceDetailWords = (device) => {
  const factors = Array.isArray(device.signed_in_with) ? device.signed_in_with : [];
  const first = factors.map((f) => FIRST_FACTOR_WORDS[f]).find(Boolean) || "";
  const second = first ? factors.map((f) => SECOND_FACTOR_WORDS[f]).find(Boolean) || "" : "";
  const ends = device.ends_at ? ` Signs out on ${fmtDate(device.ends_at)} unless it's used before then.` : "";
  return `Signed in ${fmtDateTime(device.signed_in_at)}${first}${second}.${ends}`;
};

// FF-03-R003 (2), with session_details: the devices remembered for two-step sign-in, served as ``remembered``.
// The words as approved in the product answer of 29 Dec 2026 (8175279150, card 5): R3 gives the end to the minute.
export const REMEMBERED_HEADING = "Remembered Devices";
export const REMEMBERED_NOTE = "These devices skip the two-step code when you sign in, until the date shown. Signing out everywhere forgets them.";
export const rememberedWords = (device) => `Remembered ${fmtDateTime(device.remembered_at)}. Asks for the code again after ${fmtDateTime(device.until)}.`;

export default function SessionsCard() {
  const { logout } = useAuth();
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [devices, setDevices] = useState(null);
  const [clearing, setClearing] = useState([]);
  const [remembered, setRemembered] = useState([]);
  const [thisDevice, setThisDevice] = useState(null);
  const [unread, setUnread] = useState(false);
  const [losing, setLosing] = useState(null);
  // The report needs a recent sign-in (core/lost_device.py): the server refuses an older one with this code.
  const [signInAgain, setSignInAgain] = useState(false);
  const [reads, setReads] = useState(0);

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const [{ data }, hint] = await Promise.all([api.get("/auth/devices"), tokenHint(tokens.getRefresh())]);
        if (!live) return;
        setDevices(data?.devices || []);
        setClearing(data?.clearing || []);
        setRemembered(Array.isArray(data?.remembered) ? data.remembered : []);
        setThisDevice(hint);
        setUnread(false);
      } catch {
        if (live) setUnread(true);
      }
    })();
    return () => { live = false; };
  }, [reads]);

  const signOutEverywhere = async () => {
    setBusy(true);
    try {
      await api.post("/auth/logout-all");
      toast.success("Signed out on every device.");
      await logout();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not sign out everywhere.");
      setBusy(false);
    }
  };

  const reportLost = async (device) => {
    setBusy(true);
    try {
      await api.post(`/auth/devices/${encodeURIComponent(device.id)}/lost`, { refresh_token: tokens.getRefresh() });
      toast.success(`Signed out on every device. ${device.label} is asked to clear when it next connects; until then, a copy may remain on it.`);
      await logout();
    } catch (err) {
      setBusy(false);
      if (err?.response?.status === 403 && err?.response?.headers?.["x-refusal-code"] === RECENT_SIGN_IN_REQUIRED) {
        setSignInAgain(true);
        return;
      }
      toast.error(err?.response?.data?.detail || "The device couldn't be reported lost. Try again.");
      // The list may have changed meanwhile (a device signed in again, or its session ran out): read it again.
      if (err?.response?.status === 404) { setLosing(null); setReads((n) => n + 1); }
    }
  };

  // After signing in again the person comes back here (the sign-in page returns to the page it was sent from).
  const signInFirst = async () => {
    setBusy(true);
    askForCodeAtNextSignIn();
    await logout();
  };

  const closeWarning = () => { setLosing(null); setSignInAgain(false); };

  const isThisDevice = (device) => Boolean(thisDevice && device.hint && thisDevice.startsWith(device.hint));

  return (
    <Card className="mt-6" data-testid="sessions-card">
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div className="flex-1 min-w-[min(260px,100%)]">
          <div className="label-eyebrow">Sessions</div>
          <h3 className="font-display text-2xl text-equine-ink mt-1">Sign Out Everywhere</h3>
          <p className={`${body} mt-2 max-w-xl`}>
            Ends your session on every phone, tablet and browser at once, including this one, and stops their notifications. Other devices are signed out on their next request, and what they keep stays locked on them. If a device is lost, use Report Lost below so it is cleared too.
          </p>
        </div>
        {!confirm ? (
          <button type="button" onClick={() => setConfirm(true)} data-testid="sessions-sign-out-everywhere" className="btn-secondary inline-flex items-center gap-2 whitespace-nowrap">
            <LogOut className="w-4 h-4" /> Sign Out Everywhere
          </button>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={signOutEverywhere} disabled={busy} data-testid="sessions-confirm" className="btn-primary inline-flex items-center gap-2 whitespace-nowrap disabled:opacity-50">
              {busy ? "Signing Out…" : "Yes, Sign Out Everywhere"}
            </button>
            <button type="button" onClick={() => setConfirm(false)} disabled={busy} data-testid="sessions-cancel" className="btn-secondary">Cancel</button>
          </div>
        )}
      </div>

      <div className="mt-6" data-testid="sessions-devices">
        <h4 className="font-display text-lg text-equine-ink">Signed-In Devices</h4>
        {unread && <p role="alert" className="text-sm text-equine-clay mt-2">Your devices couldn't be listed. Reload the page to try again.</p>}
        {devices && (
          <ul className="mt-2 divide-y divide-equine-graphite/40">
            {devices.map((device) => {
              const here = isThisDevice(device);
              return (
                <li key={device.id} data-testid={`sessions-device-${device.id}`} className="py-3">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <p className="text-equine-ink text-[15px]">{device.label}{here ? " (this device)" : ""}</p>
                      <p className={detail}>{device.signed_in === false ? `Signed out. Last active ${fmtDateTime(device.active_at)}` : `Active ${fmtDateTime(device.active_at)}`}</p>
                      {device.signed_in_at && (
                        <p className={detail} data-testid={`sessions-device-details-${device.id}`}>{deviceDetailWords(device)}</p>
                      )}
                    </div>
                    {!here && losing !== device.id && (
                      <button type="button" onClick={() => { setLosing(device.id); setSignInAgain(false); }} disabled={busy} data-testid={`sessions-lost-${device.id}`} className="btn-secondary min-h-[44px]">
                        Report Lost
                      </button>
                    )}
                  </div>
                  {losing === device.id && (
                    <div className="mt-3 rounded-lg border border-equine-amber/40 bg-equine-amber/5 p-3 text-sm text-equine-ink" data-testid="sessions-lost-warning">
                      <p>
                        Report {device.label} lost? You are signed out on every device, this one included, and their notifications stop. When {device.label} next connects, EquineSync clears what it keeps there. Anything on it still waiting to send is lost. Until then, a copy may remain on it.
                      </p>
                      {signInAgain && (
                        <p className="mt-3 font-medium" role="alert" data-testid="sessions-lost-sign-in-again">{SIGN_IN_AGAIN}</p>
                      )}
                      <div className="mt-3 flex flex-wrap items-center gap-2">
                        {signInAgain ? (
                          <button type="button" onClick={signInFirst} disabled={busy} data-testid="sessions-lost-sign-in" className="btn-primary disabled:opacity-50">
                            {busy ? "Signing Out…" : "Sign In Again"}
                          </button>
                        ) : (
                          <button type="button" onClick={() => reportLost(device)} disabled={busy} data-testid="sessions-lost-confirm" className="btn-primary disabled:opacity-50">
                            {busy ? "Signing Out…" : "Yes, Report Lost"}
                          </button>
                        )}
                        <button type="button" onClick={closeWarning} disabled={busy} data-testid="sessions-lost-cancel" className="btn-secondary">Cancel</button>
                      </div>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {remembered.length > 0 && (
        <div className="mt-6" data-testid="sessions-remembered">
          <h4 className="font-display text-lg text-equine-ink">{REMEMBERED_HEADING}</h4>
          <p className={detail}>{REMEMBERED_NOTE}</p>
          <ul className="mt-2 divide-y divide-equine-graphite/40">
            {remembered.map((device) => (
              <li key={device.id} data-testid={`sessions-remembered-${device.id}`} className="py-3">
                <p className="text-equine-ink text-[15px]">{device.label}</p>
                <p className={detail}>{rememberedWords(device)}</p>
              </li>
            ))}
          </ul>
        </div>
      )}

      {clearing.length > 0 && (
        <div className="mt-6" data-testid="sessions-clearing">
          <h4 className="font-display text-lg text-equine-ink">Lost Devices</h4>
          <ul className="mt-2 divide-y divide-equine-graphite/40">
            {clearing.map((request) => (
              <li key={request.id} data-testid={`sessions-clearing-${request.id}`} data-state={request.state} className="py-3">
                <p className="text-equine-ink text-[15px]">{request.label}</p>
                <p className={detail}>{clearingWords(request)}</p>
              </li>
            ))}
          </ul>
        </div>
      )}
    </Card>
  );
}
