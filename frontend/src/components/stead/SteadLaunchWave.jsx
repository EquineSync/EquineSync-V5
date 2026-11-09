// EquineSync Stead launch wave (founder answer, 8 Nov 2026: "Yes, once a day").
//
// After the still launch screen, the Stead waves once over the app while the
// app loads underneath, then fades out. Three of the accessioned V0.3.1 wave
// poses with the campaign yellow removed (backend/scripts/stead_wave_frames.py
// derives them): rest, lift, reach, lift, reach, rest.
//
// - Only where lib/steadPolicy.js allows it: both Stead switches on, inside
//   the native shell, and the web view started at the shell's start path.
// - At most once a day on a device: the local date it last played is the only
//   thing stored. Storage that cannot be read or written means no wave.
// - Opening the app from a notification ends it at once (see below).
// - Reduced motion: the still rest pose, briefly, with no fade.
// - A tap ends it at once. Decorative only: aria-hidden, no focus, no status,
//   no analytics, no backend. Nothing waits for it.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { steadLaunchWaveAllowed } from "../../lib/steadPolicy";
import { isNativeShell } from "../../lib/nativeShell";
import { prefersReducedMotion } from "./Stead";
import rest from "./stead-wave-rest.png";
import lift from "./stead-wave-lift.png";
import reach from "./stead-wave-reach.png";
import "./stead-launch-wave.css";

export const LAUNCH_WAVE_DAY_KEY = "equinesync.stead.launchWave.day";
const PROBE_KEY = "equinesync.stead.launchWave.probe";
export const WAVE_SEQUENCE = Object.freeze(["rest", "lift", "reach", "lift", "reach", "rest"]);
export const FRAME_MS = 180;
export const STILL_MS = 700;
export const FADE_MS = 240;
const POSES = Object.freeze({ rest, lift, reach });

export function localDay(now = new Date()) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

function playedOn(day) {
  try { return window.localStorage.getItem(LAUNCH_WAVE_DAY_KEY) === day; } catch { return true; }
}

// The cap only holds if the date can be written, so a store that refuses a
// write (full, blocked) means no wave rather than a wave on every start.
function canStore() {
  try {
    window.localStorage.setItem(PROBE_KEY, "1");
    window.localStorage.removeItem(PROBE_KEY);
    return true;
  } catch {
    return false;
  }
}

function markPlayed(day) {
  try { window.localStorage.setItem(LAUNCH_WAVE_DAY_KEY, day); } catch { /* checked by canStore */ }
}

// Opening the app by tapping a notification ends the wave. On a cold start the
// web view always loads the start path, and the tap arrives afterwards as a
// plugin event; both shells keep it until a listener takes it
// (retainUntilConsumed), so it reaches this listener moments after mount.
// A retained tap goes to the first listener only: if notification taps are
// ever routed to a screen, that router must own this listener and end the
// wave itself, or it will never see the cold-start tap.
// Resolve with the listener handle, never the plugin object (a Capacitor
// plugin is a thenable-looking Proxy; see native/pushRegistration.js).
async function listenForNotificationTap(onTap, stillWanted) {
  try {
    const mod = await import("@capacitor-firebase/messaging");
    if (!mod || !mod.FirebaseMessaging || !stillWanted()) return null;
    const handle = await mod.FirebaseMessaging.addListener("notificationActionPerformed", onTap);
    return handle && typeof handle.remove === "function" ? { remove: () => handle.remove() } : null;
  } catch {
    return null;
  }
}

// "wave", "still" or null, decided once at the first render. Side-effect
// free apart from the storage probe, which leaves nothing behind.
export function decideLaunchWave({ env = process.env, native, initialPath, now = new Date() } = {}) {
  if (!steadLaunchWaveAllowed({ native, initialPath }, env)) return null;
  if (playedOn(localDay(now))) return null;
  if (!canStore()) return null;
  return prefersReducedMotion() ? "still" : "wave";
}

function dropTapListener(ref) {
  const h = ref.current;
  ref.current = null;
  if (h) h.remove();
}

function initialPathname() {
  try { return window.location.pathname; } catch { return ""; }
}

export default function SteadLaunchWave({ env = process.env } = {}) {
  const [mode] = useState(() => decideLaunchWave({ env, native: isNativeShell(), initialPath: initialPathname() }));
  const [frame, setFrame] = useState(0);
  const [phase, setPhase] = useState(mode ? "playing" : "done");
  const timers = useRef([]);
  const tapHandle = useRef(null);
  const finished = useRef(mode === null);

  const end = useCallback(() => {
    timers.current.forEach(clearTimeout);
    timers.current = [];
    setPhase("done");
  }, []);

  useEffect(() => {
    if (!mode) return undefined;
    markPlayed(localDay());
    const later = (fn, ms) => timers.current.push(setTimeout(fn, ms));
    if (mode === "still") {
      later(() => setPhase("done"), STILL_MS);
    } else {
      for (let i = 1; i < WAVE_SEQUENCE.length; i += 1) later(() => setFrame(i), i * FRAME_MS);
      const finish = WAVE_SEQUENCE.length * FRAME_MS;
      later(() => setPhase((p) => (p === "done" ? p : "leaving")), finish);
      later(() => setPhase("done"), finish + FADE_MS);
    }
    let cancelled = false;
    const wanted = () => !cancelled && !finished.current;
    listenForNotificationTap(() => end(), wanted).then((h) => {
      if (!h) return;
      if (wanted()) tapHandle.current = h; else h.remove();
    });
    return () => {
      cancelled = true;
      dropTapListener(tapHandle);
      timers.current.forEach(clearTimeout);
      timers.current = [];
    };
  }, [mode, end]);

  // Once the wave is over, a later notification tap has nothing to end.
  useEffect(() => {
    if (phase !== "done") return;
    finished.current = true;
    dropTapListener(tapHandle);
  }, [phase]);

  if (phase === "done") return null;
  const pose = mode === "still" ? "rest" : WAVE_SEQUENCE[frame];
  return (
    <div
      aria-hidden="true"
      data-testid="stead-launch-wave"
      data-stead-launch={mode}
      data-stead-pose={pose}
      className={`stead-launch-wave${phase === "leaving" ? " stead-launch-wave--leaving" : ""}`}
      onClick={end}
    >
      {Object.entries(POSES).map(([name, src]) => (
        <img
          key={name}
          src={src}
          alt=""
          aria-hidden="true"
          draggable={false}
          className={`stead-launch-wave__pose${name === pose ? " stead-launch-wave__pose--on" : ""}`}
        />
      ))}
    </div>
  );
}
