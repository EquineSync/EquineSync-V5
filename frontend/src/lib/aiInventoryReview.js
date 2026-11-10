// Mirrors backend core/ai_review_provenance.OBSERVED_INVENTORY_SOURCES: a walk note is not a stock count either.
export const isObservedInventorySource = (sourceType) => ["photo_inventory", "invoice", "service_invoice", "barn_walk"].includes(sourceType);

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

// FF-05-R006: split one candidate into separate items, or merge two that are
// the same thing, during review. The choice is kept in the candidate
// dispositions (so private recovery keeps it):
//   "split_into:N" on a candidate replaces it with N parts, keys "i.1".."i.N";
//   "merged_into:<key>" on a candidate folds it into another one.
// Parts never inherit a count: each part's quantity starts unknown.
export const SPLIT_PREFIX = "split_into:";
export const MERGED_PREFIX = "merged_into:";
export const MAX_SPLIT_PARTS = 10;

const nameOf = (candidate) => (candidate && (candidate.item_name || candidate.name)) || "this candidate";

export const splitParts = (disposition) => {
  if (typeof disposition !== "string" || !disposition.startsWith(SPLIT_PREFIX)) return 0;
  const n = Number.parseInt(disposition.slice(SPLIT_PREFIX.length), 10);
  return Number.isFinite(n) ? Math.min(Math.max(n, 2), MAX_SPLIT_PARTS) : 2;
};

// Each part gets its own name, so the parts are never saved as duplicates of
// one another (official save skips a repeated name, category and place).
export const partName = (name, part) => `${name || "Item"} (part ${part})`;

const EXCLUDED = ["rejected", "duplicate"];

export const mergedTarget = (disposition) => (
  typeof disposition === "string" && disposition.startsWith(MERGED_PREFIX) ? disposition.slice(MERGED_PREFIX.length) : null
);

// The review rows for a candidate list. `dispositionOf(suffix)` reads the
// disposition stored for a row key suffix ("2" or "2.1").
export const inventoryReviewEntries = (candidates, dispositionOf) => {
  const rows = [];
  (candidates || []).forEach((candidate, index) => {
    const parts = splitParts(dispositionOf(String(index)));
    if (!parts) {
      rows.push({ suffix: String(index), sourceIndex: index, candidate, splitPart: null });
      return;
    }
    const notes = Array.isArray(candidate.notes) ? candidate.notes.filter((n) => typeof n === "string") : [];
    for (let part = 1; part <= parts; part += 1) {
      rows.push({
        suffix: `${index}.${part}`, sourceIndex: index, splitPart: { part, of: parts, from: nameOf(candidate) },
        candidate: { ...candidate, quantity: null, item_name: partName(candidate.item_name || candidate.name, part),
          notes: [...notes, `Part ${part} of ${parts} split in review from "${nameOf(candidate)}".`] },
      });
    }
  });
  const present = new Set(rows.map((row) => row.suffix));
  for (const row of rows) {
    const target = mergedTarget(dispositionOf(row.suffix));
    // A merge into a row that no longer exists, into itself, into a merged
    // row, or into one rejected or marked duplicate is ignored: the item is
    // never lost with a row it was folded into.
    row.mergedInto = target && target !== row.suffix && present.has(target)
      && !mergedTarget(dispositionOf(target)) && !EXCLUDED.includes(dispositionOf(target)) ? target : null;
  }
  for (const row of rows) {
    const merged = rows.filter((other) => other.mergedInto === row.suffix);
    row.mergedFrom = merged.map((other) => other.suffix);
    if (merged.length) {
      const notes = Array.isArray(row.candidate.notes) ? row.candidate.notes : [];
      row.candidate = { ...row.candidate, notes: [...notes, ...merged.map((other) => {
        const where = other.candidate.source_reference && other.candidate.source_reference.description;
        return `Merged in review with "${nameOf(other.candidate)}" as the same item${where ? ` (seen at: ${where})` : ""}.`;
      })] };
    }
  }
  return rows;
};

// Rows that become official records: not rejected, duplicate, split or merged away.
export const savedInventoryRow = (row, disposition) => !row.mergedInto
  && !["rejected", "duplicate"].includes(disposition) && !splitParts(disposition);
