export const isObservedInventorySource = (sourceType) => ["photo_inventory", "invoice", "service_invoice"].includes(sourceType);

export const hasCurrentQuantity = (value) => value !== null && value !== undefined && String(value).trim() !== "";

// Source observations are not current stock or a confirmed storage location.
// Explicit edits win, including zero and an intentionally cleared value. Never
// apply new defaults to an already reviewed unit or an exact pending command.
export const inventoryReviewFields = (sourceType, candidate, edits = {}, preserve = false) => ({
  ...candidate,
  ...(!preserve && isObservedInventorySource(sourceType) ? { quantity: null, storage_location: null } : {}),
  ...edits,
});

const percent = (value) => `${Math.round(value * 100)}%`;

// FF-05-R006: where one object sits in a room photo, as the draft reported it.
export const photoReference = (candidate = {}) => {
  const reference = candidate.source_reference;
  if (!reference || typeof reference !== "object") return "Where in the photo: not given.";
  const region = Array.isArray(reference.region_xywh) && reference.region_xywh.length === 4
    && reference.region_xywh.every(Number.isFinite) ? reference.region_xywh : null;
  const area = region ? `about ${percent(region[0])} to ${percent(region[0] + region[2])} across and ${percent(region[1])} to ${percent(region[1] + region[3])} down` : null;
  const parts = [reference.description, area].filter((part) => typeof part === "string" && part.trim());
  return parts.length ? `Where in the photo: ${parts.join(", ")}.` : "Where in the photo: not given.";
};

export const inventoryObservation = (sourceType, candidate = {}) => {
  if (!isObservedInventorySource(sourceType)) return null;
  const quantity = hasCurrentQuantity(candidate.quantity) ? `${candidate.quantity}${candidate.unit ? ` ${candidate.unit}` : ""}` : "Unknown";
  return {
    quantity: sourceType === "photo_inventory"
      ? `Observed in photo (not total stock): ${quantity}`
      : `Purchased quantity: ${quantity} (not current stock)`,
    location: candidate.storage_location ? `Source placement: ${candidate.storage_location} — actual storage is unverified.` : "Actual storage location is unknown.",
    notes: Array.isArray(candidate.notes) ? candidate.notes.filter((note) => typeof note === "string") : [],
    reference: sourceType === "photo_inventory" ? photoReference(candidate) : null,
    category: sourceType === "photo_inventory" ? "The category describes what is visible. It does not mean the item is safe or fit to use." : null,
  };
};
