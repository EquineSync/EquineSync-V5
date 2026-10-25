import { inventoryObservation, photoReference } from "./aiInventoryReview";

// FF-05-R006: each object from a room photo keeps where it was seen; unknown
// stays unknown; the category is not a safety statement.
test("a photo candidate shows where it was seen in the photo", () => {
  const candidate = { item_name: "Saddle", quantity: null,
    source_reference: { region_xywh: [0.1, 0.2, 0.3, 0.25], description: "left rack, top shelf" } };
  const observation = inventoryObservation("photo_inventory", candidate);
  expect(observation.quantity).toBe("Observed in photo (not total stock): Unknown");
  expect(observation.reference).toBe("Where in the photo: left rack, top shelf, about 10% to 40% across and 20% to 45% down.");
  expect(observation.category).toMatch(/does not mean the item is safe/);
});

test("a missing or malformed reference says so instead of guessing", () => {
  expect(photoReference({})).toBe("Where in the photo: not given.");
  expect(photoReference({ source_reference: { region_xywh: [1, 2], description: " " } })).toBe("Where in the photo: not given.");
  expect(photoReference({ source_reference: { region_xywh: ["a", 0, 1, 1], description: "rack" } })).toBe("Where in the photo: rack.");
  expect(inventoryObservation("invoice", { quantity: 3 }).reference).toBeNull();
});
