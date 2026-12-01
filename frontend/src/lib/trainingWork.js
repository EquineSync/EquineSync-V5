import { distinguishLabels } from "./eventRiderLabels";

// The activity categories accepted for both a planned item and an actual segment.
export const workCategories = {
  ride: "Ride",
  lunge: "Lunge",
  groundwork: "Groundwork",
  hand_walk: "Hand walk",
  other: "Other",
};

export const activityName = value => workCategories[value] || "Activity unavailable";

// Use the returned ID as context only where different choices share a name.
export function workChoiceLabels(entries, noun) {
  const choices = Array.from(new Map(entries), ([id, name]) => ({ id, label: name || id, context: id }));
  return new Map(distinguishLabels(choices, noun).map(({ id, label }) => [id, label]));
}
