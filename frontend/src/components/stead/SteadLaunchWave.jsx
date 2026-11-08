// EquineSync Stead launch wave (founder answer, 8 Nov 2026: "Yes, once a day").
//
// After the still launch screen, the Stead waves once over the app while the
// app loads underneath, then fades out. Three of the accessioned V0.3.1 wave
// poses with the campaign yellow removed (backend/scripts/stead_wave_frames.py
// derives them byte for byte): rest, lift, reach, lift, reach, rest.
//
// - Only where lib/steadPolicy.js allows it: both Stead switches on, inside
//   the native shell, and the web view started at the shell's start path.
// - At most once a day on a device: the local date it last played is the only
//   thing stored. Unreadable storage means no wave.
// - Reduced motion: the still rest pose, briefly, with no fade.
// - A tap ends it at once. Decorative only: aria-hidden, no focus, no status,
//   no analytics, no backend. Nothing waits for it.
import React, { useEffect, useState } from "react";
import { steadLaunchWaveAllowed } from "../../lib/steadPolicy";
import { isNativeShell } from "../../lib/nativeShell";
import { prefersReducedMotion } from "./Stead";
import rest from "./stead-wave-rest.png";
import lift from "./stead-wave-lift.png";
import reach from "./stead-wave-reach.png";
import "./stead-launch-wave.css";

export const LAUNCH_WAVE_DAY_KEY = "equinesync.stead.launchWave.day";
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

function markPlayed(day) {
  try { window.localStorage.setItem(LAUNCH_WAVE_DAY_KEY, day); } catch { /* no wave next time either */ }
}

// "wave", "still" or null, decided once at the first render.
export function decideLaunchWave({ env = process.env, native, initialPath, now = new Date() } = {}) {
  if (!steadLaunchWaveAllowed({ native, initialPath }, env)) return null;
  if (playedOn(localDay(now))) return null;
  return prefersReducedMotion() ? "still" : "wave";
}

function initialPathname() {
  try { return window.location.pathname; } catch { return ""; }
}

export default function SteadLaunchWave({ env = process.env } = {}) {
  const [mode] = useState(() => decideLaunchWave({ env, native: isNativeShell(), initialPath: initialPathname() }));
  const [frame, setFrame] = useState(0);
  const [phase, setPhase] = useState(mode ? "playing" : "done");

  useEffect(() => {
    if (!mode) return undefined;
    markPlayed(localDay());
    const timers = [];
    if (mode === "still") {
      timers.push(setTimeout(() => setPhase("done"), STILL_MS));
    } else {
      for (let i = 1; i < WAVE_SEQUENCE.length; i += 1) {
        timers.push(setTimeout(() => setFrame(i), i * FRAME_MS));
      }
      const end = WAVE_SEQUENCE.length * FRAME_MS;
      timers.push(setTimeout(() => setPhase("leaving"), end));
      timers.push(setTimeout(() => setPhase("done"), end + FADE_MS));
    }
    return () => timers.forEach(clearTimeout);
  }, [mode]);

  if (phase === "done") return null;
  const pose = mode === "still" ? "rest" : WAVE_SEQUENCE[frame];
  return (
    <div
      aria-hidden="true"
      data-testid="stead-launch-wave"
      data-stead-launch={mode}
      data-stead-pose={pose}
      className={`stead-launch-wave${phase === "leaving" ? " stead-launch-wave--leaving" : ""}`}
      onClick={() => setPhase("done")}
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
