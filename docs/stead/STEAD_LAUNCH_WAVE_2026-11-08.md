# Stead launch wave, V5 Stead 1.1.0 (8 Nov 2026)

## Founder answer

On 8 Nov 2026 at about 21:47Z, in the lead session, the founder was asked: "Build the four-pose wave after the still launch screen, overriding NAV-FD-008?" They answered "Yes, once a day".

What the answer covers, as proposed to the founder just before:
- The Stead waves once, as the app's first screen, after the still launch screen.
- It plays at most once a day on a device.
- It sits behind a switch that starts off.
- Reduced motion shows the still pose instead.
- Opening the app from a notification or a link doesn't show it.

On NAV-FD-008: the founder ruled on 20 Sep 2026 that the rule is about the campaign yellow field, not the mascot (`STEAD_V5_ACCESSION_EVIDENCE_2026-09-20.md`). The wave frames have the yellow removed, as the badge does, so no campaign yellow reaches the shell. The founder also approved the launch use explicitly.

Launch screen: the founder chose option B, the medallion, on 8 Nov 2026 at about 22:29Z. B sits on the brand guide's Sidebar Gradient, `#232734` at the top to `#2E3550` at the bottom. The wave's background in `stead-launch-wave.css` is that same gradient, so the hand-off from launch screen to wave doesn't flash. B is built separately. Until it ships, the shell's launch screen is still plain white, so the wave's switch should stay off until B is live. If either background changes, change both together.

## Frames

The source is the accessioned strip `docs/stead/v0.3.1/Equine Sync Stead Wave.jpeg`: four poses on the campaign yellow field. `backend/scripts/stead_wave_frames.py` derives the frames:
1. Removes the flat yellow, and gives the partly see-through edge pixels the artwork's outline colour, so no yellow fringe shows on any background.
2. Splits the strip into its four figures.
3. Places each figure so its hind hooves and ground line land on the same point, so the horse stays planted and only the foreleg moves.
4. Writes 360 px PNGs.

The output is byte-stable for the pinned Pillow and numpy on one platform. `backend/tests/test_service_register_and_stead.py` re-derives it on every CI run and compares premultiplied pixels, within two levels per channel. It compares pixels rather than file bytes because PNG compression can differ between platforms and Pillow builds. The 1.1.0 accession pins the shipped bytes themselves.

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
- At most once a day per device. The only thing stored is the local date it last played (`localStorage`, `equinesync.stead.launchWave.day`). If storage can't be read or won't take a write, there's no wave: the daily cap can't hold without the date, so it plays never rather than on every start. This is the one durable value Stead keeps. The badge's reveal stays capped per session with nothing durable (FD-2026-09-20-29); the founder's "once a day" asks for a date.

**How it plays**
- rest, lift, reach, lift, reach, rest, at 180 ms each (about 1.1 s), then a 240 ms fade.
- Under reduced motion: the still rest pose for 700 ms, with no frames and no fade.
- It covers the app while the app loads underneath, so nothing waits for it.
- A tap ends it at once and clears its timers, so nothing comes back afterwards. During the fade it no longer takes taps.
- Decorative only: `aria-hidden`, nothing focusable, no text, no status, no analytics, no backend.

**Notifications.**
- **The problem.** On a cold start the web view always loads the start path, so the start-path rule alone can't tell a notification open from any other open.
- **The fix.** The tap arrives moments later as a plugin event (`notificationActionPerformed` from `@capacitor-firebase/messaging`). Both shells keep that event until a listener takes it (`retainUntilConsumed`), and the wave listens from the moment it mounts, so a notification open ends the wave at once. The listener is removed as soon as the wave is over.
- **Caveat for later.** A retained tap goes to the first listener only. If notification taps are ever routed to a screen, that router must own this listener and end the wave itself.
- **Links.** A link into the app that changes the first path gets no wave.

**Serious screens.** The policy's denied routes and denied states don't apply to the wave. It plays before any screen or data has loaded, so there is nothing to classify. That is an exception to NAV-REQ-017 ("unknown classification means suppression") for this one surface. The founder approved this exception on 9 Nov 2026 at about 03:15Z (decisions list item 14e: "Yes"), after approving the wave itself on 8 Nov. It covers the app for at most about 1.3 seconds, and ends at once on a tap or a notification open.

**Screen readers.** The wave is hidden from assistive technology. While it is up (about 1.3 seconds), a tap meant for something underneath ends the wave instead of reaching it.

## Records

The app root mounts the wave through `frontend/src/components/LaunchMoment.jsx`, so `App.js` never names Stead and the guard test still covers the router file. V5 Stead 1.1.0 is accessioned over `frontend/src/components/stead/` in `docs/stead/STEAD_V5_1.1.0_ACCESSION.json`. The 1.0.0 record stays as it was. Its three files (Stead.jsx, stead-default.png, stead.css) are unchanged and still match it byte for byte.
