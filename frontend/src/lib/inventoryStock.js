import { fmtQuantity, quantityParts } from "./api";

const DECIMAL_QUANTITY = /^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$/;

// An observation or reviewed draft can deliberately leave current stock unknown.
export const hasKnownStockQuantity = (value) =>
  (typeof value === "number" || typeof value === "string")
  && DECIMAL_QUANTITY.test(String(value).trim()) && Number.isFinite(Number(value));
export const stockQuantityParts = (value, unit) => hasKnownStockQuantity(value)
  ? quantityParts(value, unit)
  : { quantity: "Unknown", unit: String(unit || "").trim() };
export const stockQuantityLabel = (value, unit) => hasKnownStockQuantity(value)
  ? fmtQuantity(value, unit) : ["Unknown", String(unit || "").trim()].filter(Boolean).join(" ");
export const hasLowStockEvidence = (item) => hasKnownStockQuantity(item.quantity) && item.low_stock === true;

export const parseStockQuantityInput = (value) => {
  if (value == null || String(value).trim() === "") return null;
  if (!hasKnownStockQuantity(value)) throw new Error("On hand must be a finite decimal number or left unknown.");
  return Number(value);
};
