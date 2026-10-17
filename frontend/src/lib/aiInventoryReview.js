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

export const inventoryObservation = (sourceType, candidate = {}) => {
  if (!isObservedInventorySource(sourceType)) return null;
  const quantity = hasCurrentQuantity(candidate.quantity) ? `${candidate.quantity}${candidate.unit ? ` ${candidate.unit}` : ""}` : "Unknown";
  return {
    quantity: sourceType === "photo_inventory"
      ? `Observed in photo (not total stock): ${quantity}`
      : `Purchased quantity: ${quantity} (not current stock)`,
    location: candidate.storage_location ? `Source placement: ${candidate.storage_location} — actual storage is unverified.` : "Actual storage location is unknown.",
    notes: Array.isArray(candidate.notes) ? candidate.notes.filter((note) => typeof note === "string") : [],
  };
};
