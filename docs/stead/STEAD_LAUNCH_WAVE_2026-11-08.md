# Stead launch wave, V5 Stead 1.1.0 (8 Nov 2026)

## Founder answer

On 8 Nov 2026 at about 21:47Z, in the lead session, the founder was asked: "Build the four-pose wave after the still launch screen, overriding NAV-FD-008?" They answered "Yes, once a day".

What the answer covers:
- The Stead waves once, as the app's first screen, after the still launch screen.
- It plays at most once a day on a device.
- It sits behind a switch that starts off.
- Reduced motion shows the still pose instead.

On NAV-FD-008: the founder ruled on 20 Sep 2026 that the rule is about the campaign yellow field, not the mascot (`STEAD_V5_ACCESSION_EVIDENCE_2026-09-20.md`). The wave frames have the yellow removed, as the badge does, so no campaign yellow reaches the shell. The founder also approved the launch use explicitly.

Still open: launch screen option A or B (the still screen). The wave's background is white, to match the launch screen the shell has today. When the still screen changes, the background in `stead-launch-wave.css` changes with it.

## Frames

The source is the accessioned strip `docs/stead/v0.3.1/Equine Sync Stead Wave.jpeg`: four poses on the campaign yellow field. `backend/scripts/stead_wave_frames.py` derives the frames:
1. Removes the flat yellow, and gives the partly see-through edge pixels the artwork's outline colour, so no yellow fringe shows on any background.
2. Splits the strip into its four figures.
3. Places each figure so its hind hooves and ground line land on the same point, so the horse stays planted and only the foreleg moves.
4. Writes 360 px PNGs.

The output is byte-stable for the pinned Pillow and numpy, and `backend/tests/test_service_register_and_stead.py` re-derives it on every CI run.

Three of the four poses ship:

| File | Pose in the strip | Use |
| --- | --- | --- |
| `stead-wave-rest.png` | 4, standing | first and last frame; the still pose under reduced motion |
| `stead-wave-lift.png` | 2, foreleg lifted | frames 2 and 4 |
| `stead-wave-reach.png` | 3, foreleg out | frames 3 and 5 |

Pose 1 is not shipped. It is the strip's first standing pose, but it sits further forward over its hind hooves than the other three, so a loop through it makes the horse jump.

## Behaviour (`frontend/src/components/stead/SteadLaunchWave.jsx`)

**When it plays**
- Only when `lib/steadPolicy.js` allows it:
  - `REACT_APP_ENABLE_STEAD` and `REACT_APP_ENABLE_STEAD_LAUNCH_WAVE` are both exactly `true`;
  - the app is inside the native shell;
  - the web view started at the shell's start path `/`.
- Any other first path, the sign-in page included, gets no wave. A plain browser never gets it.
- At most once a day per device. The only thing stored is the local date it last played (`localStorage`, `equinesync.stead.launchWave.day`). If storage can't be read, there's no wave. This is the one durable value Stead keeps. The badge's reveal stays capped per session with nothing durable (FD-2026-09-20-29); the founder's "once a day" asks for a date.

**How it plays**
- rest, lift, reach, lift, reach, rest, at 180 ms each (about 1.1 s), then a 240 ms fade.
- Under reduced motion: the still rest pose for 700 ms, with no frames and no fade.
- It covers the app while the app loads underneath, so nothing waits for it.
- A tap ends it at once.
- Decorative only: `aria-hidden`, nothing focusable, no text, no status, no analytics, no backend.

**Notifications.** Opening the app from a notification today lands on the start page, the same as any open, because notification taps don't route anywhere yet. So the wave can play then too, at most once that day. A tap ends it. Once notification taps open the item itself, the start-path rule skips the wave for them with no change here.

## Records

V5 Stead 1.1.0 is accessioned over `frontend/src/components/stead/` in `docs/stead/STEAD_V5_1.1.0_ACCESSION.json`. The 1.0.0 record stays as it was. Its three files (Stead.jsx, stead-default.png, stead.css) are unchanged and still match it byte for byte.
