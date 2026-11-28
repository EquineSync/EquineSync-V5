// The activity categories accepted for both a planned item and an actual segment.
export const workCategories = {
  ride: "Ride",
  lunge: "Lunge",
  groundwork: "Groundwork",
  hand_walk: "Hand walk",
  other: "Other",
};

export const activityName = value => workCategories[value] || "Activity unavailable";
