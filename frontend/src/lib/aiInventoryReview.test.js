import { inventoryObservation, inventoryReviewEntries, photoReference, savedInventoryRow } from "./aiInventoryReview";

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


test("a candidate split in review becomes separate parts with unknown counts", () => {
  const dispositions = { 0: "split_into:2" };
  const rows = inventoryReviewEntries([{ item_name: "Saddles", quantity: 3, notes: ["rack"] }, { item_name: "Bucket" }],
    (s) => dispositions[s]);
  expect(rows.map((r) => r.suffix)).toEqual(["0.1", "0.2", "1"]);
  expect(rows[0].candidate.quantity).toBeNull();
  expect(rows[1].candidate.notes).toEqual(["rack", 'Part 2 of 2 split in review from "Saddles".']);
  expect(rows.every((r) => savedInventoryRow(r, dispositions[r.suffix]))).toBe(true);
});

test("a candidate merged into another is folded in, not saved twice", () => {
  const dispositions = { 1: "merged_into:0", 2: "merged_into:9", 3: "merged_into:1" };
  const rows = inventoryReviewEntries([{ item_name: "Hay" }, { item_name: "Hay bales" }, { item_name: "Rope" }, { item_name: "Net" }],
    (s) => dispositions[s]);
  expect(rows[1].mergedInto).toBe("0");
  expect(rows[0].mergedFrom).toEqual(["1"]);
  expect(rows[0].candidate.notes).toEqual(['Merged in review with "Hay bales" as the same item.']);
  expect(rows[2].mergedInto).toBeNull();  // target does not exist: ignored
  expect(rows[3].mergedInto).toBeNull();  // target is itself merged away: no chains
  expect(rows.filter((r) => savedInventoryRow(r, dispositions[r.suffix])).map((r) => r.suffix)).toEqual(["0", "2", "3"]);
});

test("parts are named apart, and a merge into a rejected candidate is undone rather than lost", () => {
  const split = inventoryReviewEntries([{ item_name: "Saddles" }], (s) => ({ 0: "split_into:2" })[s]);
  expect(split.map((r) => r.candidate.item_name)).toEqual(["Saddles (part 1)", "Saddles (part 2)"]);
  const dispositions = { 0: "rejected", 1: "merged_into:0" };
  const rows = inventoryReviewEntries([{ item_name: "Hay" }, { item_name: "Hay bales" }], (s) => dispositions[s]);
  expect(rows[1].mergedInto).toBeNull();
  expect(rows.filter((r) => savedInventoryRow(r, dispositions[r.suffix])).map((r) => r.suffix)).toEqual(["1"]);
});
