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

// Until the last page, another choice may still share any of the visible names.
export function workChoiceLabels(entries, noun, partial = false) {
  const choices = Array.from(new Map(entries), ([id, name]) => ({
    id, context: id, label: partial && name && name !== id ? `${name} · ${id}` : name || id,
  }));
  return new Map(distinguishLabels(choices, noun).map(({ id, label }) => [id, label]));
}
