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
// The owners and families page: the owner Priya Raman's own account, joined to
// the sample barn through a real owner-record invitation.
import ownerCareStill from "../../assets/landing/product/owner-care-still.jpg";
import ownerCareStillWebp from "../../assets/landing/product/owner-care-still.webp";
import ownerTrainingStill from "../../assets/landing/product/owner-training-still.jpg";
import ownerTrainingStillWebp from "../../assets/landing/product/owner-training-still.webp";
import ownerBillStill from "../../assets/landing/product/owner-bill-still.jpg";
import ownerBillStillWebp from "../../assets/landing/product/owner-bill-still.webp";

// The trainers and riders pages: the trainer Elise Moreau's and the rider Grace
// Kim's own accounts (a staff invitation, and a rider login issued by the barn).
import trainerLessonsStill from "../../assets/landing/product/trainer-lessons-still.jpg";
import trainerLessonsStillWebp from "../../assets/landing/product/trainer-lessons-still.webp";
import trainerShareClip from "../../assets/landing/product/trainer-share.webp";
import trainerShareStill from "../../assets/landing/product/trainer-share-still.jpg";
import trainerShareStillWebp from "../../assets/landing/product/trainer-share-still.webp";
import trainerPracticeClip from "../../assets/landing/product/trainer-practice.webp";
import trainerPracticeStill from "../../assets/landing/product/trainer-practice-still.jpg";
import trainerPracticeStillWebp from "../../assets/landing/product/trainer-practice-still.webp";
import trainerRosterStill from "../../assets/landing/product/trainer-roster-still.jpg";
import trainerRosterStillWebp from "../../assets/landing/product/trainer-roster-still.webp";
import riderScheduleStill from "../../assets/landing/product/rider-schedule-still.jpg";
import riderScheduleStillWebp from "../../assets/landing/product/rider-schedule-still.webp";
import riderJoinClip from "../../assets/landing/product/rider-join.webp";
import riderJoinStill from "../../assets/landing/product/rider-join-still.jpg";
import riderJoinStillWebp from "../../assets/landing/product/rider-join-still.webp";
import riderPracticeStill from "../../assets/landing/product/rider-practice-still.jpg";
import riderPracticeStillWebp from "../../assets/landing/product/rider-practice-still.webp";

// The providers page: the vet Dr. Amara Okafor's own account (a staff invitation as a
// veterinarian), granted Juniper and Atlas by the barn; the owner's side is Priya Raman's.
import providerCenterStill from "../../assets/landing/product/provider-center-still.jpg";
import providerCenterStillWebp from "../../assets/landing/product/provider-center-still.webp";
import providerRecommendClip from "../../assets/landing/product/provider-recommend.webp";
import providerRecommendStill from "../../assets/landing/product/provider-recommend-still.jpg";
import providerRecommendStillWebp from "../../assets/landing/product/provider-recommend-still.webp";
import providerBillStill from "../../assets/landing/product/provider-bill-still.jpg";
import providerBillStillWebp from "../../assets/landing/product/provider-bill-still.webp";
import ownerRecommendationStill from "../../assets/landing/product/owner-recommendation-still.jpg";
import ownerRecommendationStillWebp from "../../assets/landing/product/owner-recommendation-still.webp";

export const ROLE_CAPTURES = {
  providerCenter: {
    still: providerCenterStill,
    stillWebp: providerCenterStillWebp,
    aspect: "1888 / 1006",
    alt: "A vet's Service Provider Center, with buttons for her recommendations and invoices, and four notes: she sees the horses shared with her and their vet and farrier records, her visit notes are read by everyone the horse's records are shared with, the barn's own billing stays with the barn, and she only sees the horses she has been given access to.",
  },
  providerRecommend: {
    clip: providerRecommendClip,
    still: providerRecommendStill,
    stillWebp: providerRecommendStillWebp,
    aspect: "930 / 820",
    label: "a vet sending a recommendation",
    alt: "A vet chooses Juniper and Exercise, types that Juniper should be hand-walked for two weeks before light trot work, and sends it. It waits for a decision, and nothing changes until it is accepted.",
  },
  providerBill: {
    still: providerBillStill,
    stillWebp: providerBillStillWebp,
    aspect: "852 / 1552",
    alt: "A vet's Bill a visit form for Atlas: a dental float and sedation, a due date, a subtotal of $205 and a note to the owner, ready to create.",
  },
  ownerRecommendation: {
    still: ownerRecommendationStill,
    stillWebp: ownerRecommendationStillWebp,
    alt: "The owner's phone showing an exercise recommendation from Dr. Amara Okafor, hand-walking for two weeks then light trot work, waiting for a decision, with Accept and Decline buttons.",
  },
  trainerLessons: {
    still: trainerLessonsStill,
    stillWebp: trainerLessonsStillWebp,
    alt: "A trainer's lesson program: upcoming lessons by date with each rider, horse and focus, the barn's safety stops, and the trainer's riders with their level and goals.",
  },
  trainerShare: {
    clip: trainerShareClip,
    still: trainerShareStill,
    stillWebp: trainerShareStillWebp,
    label: "a trainer sharing a session with the owner",
    alt: "A trainer's training log: Juniper's dressage session with its rating, notes and homework is shared with the owner, and is marked shared with owner, like Atlas's session below it.",
  },
  trainerPractice: {
    clip: trainerPracticeClip,
    still: trainerPracticeStill,
    stillWebp: trainerPracticeStillWebp,
    aspect: "944 / 761",
    label: "a trainer adding to a rider's practice list",
    alt: "A trainer types a new item on a rider's practice list, sitting trot without stirrups, adds it, and it joins the two items already on the list. The page says the family can see it.",
  },
  trainerRoster: {
    still: trainerRosterStill,
    stillWebp: trainerRosterStillWebp,
    aspect: "944 / 452",
    alt: "A trainer's Saturday group lesson, capacity four, with the roster for 5 December: one rider booked, nobody on the waitlist, and a box to block a day off.",
  },
  riderSchedule: {
    still: riderScheduleStill,
    stillWebp: riderScheduleStillWebp,
    alt: "A rider's phone showing her lesson schedule: three private lessons on Rocco with her trainer, each with a Prepare for lesson button, and a group lesson below.",
  },
  riderJoin: {
    clip: riderJoinClip,
    still: riderJoinStill,
    stillWebp: riderJoinStillWebp,
    label: "a rider joining a group lesson",
    alt: "A rider's phone showing the 5 December group lesson with Elise M.: 60 minutes, four of four places available, and a Join lesson button.",
  },
  riderPractice: {
    still: riderPracticeStill,
    stillWebp: riderPracticeStillWebp,
    alt: "A rider's phone showing her practice list from her trainer: three items, each with a link to log her practice, and a note that there is no score here.",
  },
  ownerCare: {
    still: ownerCareStill,
    stillWebp: ownerCareStillWebp,
    alt: "The owner's phone showing Juniper's current care instructions: senior feed, 3 lb, at 7 am and 5 pm, beet pulp soaked for 20 minutes, a hoof supplement, and a note that she eats slowly.",
  },
  ownerTraining: {
    still: ownerTrainingStill,
    stillWebp: ownerTrainingStillWebp,
    alt: "The owner's phone showing Atlas's training notes: three sessions this week, each shared by the trainer with its rating, from trot poles and a small grid to a course of eight fences and canter transitions.",
  },
  ownerBill: {
    still: ownerBillStill,
    stillWebp: ownerBillStillWebp,
    aspect: "926 / 697",
    alt: "An owner's bill for November: board for Juniper and Atlas, a farrier visit and three lessons, each with its service dates, then the subtotal, the service fee and the amount due, with a Pay button.",
  },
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
