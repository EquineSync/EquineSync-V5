// The product captures the role switcher and the role pages can show, by key.
// Each is a real screen of a sample barn (see lib/roleShowcaseContent.js), with
// a still for readers who ask for reduced motion, and words that say what it
// shows for readers who cannot see it.
import barnUpdateClip from "../../assets/landing/product/barn-update.webp";
import barnUpdateStill from "../../assets/landing/product/barn-update-still.jpg";
import barnUpdateStillWebp from "../../assets/landing/product/barn-update-still.webp";
import ownerUpdatesClip from "../../assets/landing/product/owner-updates.webp";
import ownerUpdatesStill from "../../assets/landing/product/owner-updates-still.jpg";
import ownerUpdatesStillWebp from "../../assets/landing/product/owner-updates-still.webp";
import barnBroadcastClip from "../../assets/landing/product/barn-broadcast.webp";
import barnBroadcastStill from "../../assets/landing/product/barn-broadcast-still.jpg";
import barnBroadcastStillWebp from "../../assets/landing/product/barn-broadcast-still.webp";
import ownerBroadcastStill from "../../assets/landing/product/owner-broadcast-still.jpg";
import ownerBroadcastStillWebp from "../../assets/landing/product/owner-broadcast-still.webp";
// 21 Nov 2026, the barns page: the same sample barn, captured on a local
// production build against the real API (see the role pages' PR for how).
import barnTodayClip from "../../assets/landing/product/barn-today.webp";
import barnTodayStill from "../../assets/landing/product/barn-today-still.jpg";
import barnTodayStillWebp from "../../assets/landing/product/barn-today-still.webp";
import barnArenaClip from "../../assets/landing/product/barn-arena.webp";
import barnArenaStill from "../../assets/landing/product/barn-arena-still.jpg";
import barnArenaStillWebp from "../../assets/landing/product/barn-arena-still.webp";
import barnStallsStill from "../../assets/landing/product/barn-stalls-still.jpg";
import barnStallsStillWebp from "../../assets/landing/product/barn-stalls-still.webp";
import ownerScheduleStill from "../../assets/landing/product/owner-schedule-still.jpg";
import ownerScheduleStillWebp from "../../assets/landing/product/owner-schedule-still.webp";

export const ROLE_CAPTURES = {
  barnToday: {
    clip: barnTodayClip,
    still: barnTodayStill,
    stillWebp: barnTodayStillWebp,
    aspect: "928 / 580",
    label: "a groom ticking off a task",
    alt: "The barn's Today board: a re-wrap for Juniper and a bring-in from the east paddock are due now, with Atlas's evening medication coming up. The bring-in is ticked off and leaves the board.",
  },
  barnArena: {
    clip: barnArenaClip,
    still: barnArenaStill,
    stillWebp: barnArenaStillWebp,
    label: "a barn confirming an arena booking",
    alt: "The barn's arena schedule for the week, with open rides, Juniper's flatwork and Thursday's footing work. A requested lunging slot for Maple is confirmed and changes from requested to reserved.",
  },
  barnStalls: {
    still: barnStallsStill,
    stillWebp: barnStallsStillWebp,
    aspect: "1888 / 824",
    alt: "The stall map: five stalls occupied by Juniper, Atlas, Maple, Rocco and Biscuit, three open, one held for a horse arriving Monday and one out of use for maintenance.",
  },
  ownerSchedule: {
    still: ownerScheduleStill,
    stillWebp: ownerScheduleStillWebp,
    alt: "The owner's phone showing the barn schedule: the barn's note that the outdoor arena is closed Thursday morning, then lessons and open rides by date and time, with no other client's name on them.",
  },
  barnUpdate: {
    clip: barnUpdateClip,
    still: barnUpdateStill,
    stillWebp: barnUpdateStillWebp,
    label: "a barn publishing an update",
    alt: "A barn manager types an update about a horse named Juniper, saves it as a draft and publishes it to the owner.",
  },
  ownerUpdates: {
    clip: ownerUpdatesClip,
    still: ownerUpdatesStill,
    stillWebp: ownerUpdatesStillWebp,
    // Not the landing showcase's "an owner reading updates": both can be on the page at once, and each Pause button
    // needs its own name.
    label: "the owner's phone with updates from the barn",
    alt: "The owner's phone, scrolling to a list of updates from the barn about her horses Juniper and Atlas.",
  },
  barnBroadcast: {
    clip: barnBroadcastClip,
    still: barnBroadcastStill,
    stillWebp: barnBroadcastStillWebp,
    aspect: "944 / 780",
    label: "a barn sending a broadcast",
    alt: "A barn manager reviews the two people who will receive a broadcast, types that the outdoor arena is closed on Thursday morning, and sends it.",
  },
  ownerBroadcast: {
    still: ownerBroadcastStill,
    stillWebp: ownerBroadcastStillWebp,
    alt: "The owner's phone showing a message from the barn: the outdoor arena is closed on Thursday morning, with a box to reply privately.",
  },
};
