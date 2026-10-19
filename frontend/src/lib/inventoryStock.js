import { fmtQuantity, quantityParts } from "./api";

// An observation or reviewed draft can deliberately leave current stock unknown.
export const hasKnownStockQuantity = (value) =>
  (typeof value === "number" || typeof value === "string")
  && String(value).trim() !== "" && Number.isFinite(Number(value));
export const stockQuantityParts = (value, unit) => hasKnownStockQuantity(value)
  ? quantityParts(value, unit)
  : { quantity: "Unknown", unit: String(unit || "").trim() };
export const stockQuantityLabel = (value, unit) => hasKnownStockQuantity(value)
  ? fmtQuantity(value, unit) : ["Unknown", String(unit || "").trim()].filter(Boolean).join(" ");
export const hasLowStockEvidence = (item) => hasKnownStockQuantity(item.quantity) && item.low_stock === true;
