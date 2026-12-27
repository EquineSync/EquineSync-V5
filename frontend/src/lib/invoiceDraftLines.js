// Exact USD-cent previews for the invoice editor. No service-line rounding
// policy is configured yet: a fractional-cent result needs correction, not an
// invented rounding rule. The API repeats this validation authoritatively.
const MAX_CENTS = BigInt(Number.MAX_SAFE_INTEGER);

const decimalParts = (value) => {
  const text = String(value ?? "").trim();
  if (!text || text.length > 64) return null;
  const match = /^(?:([0-9]+)(?:\.([0-9]*))?|\.([0-9]+))(?:e([+-]?[0-9]+))?$/i.exec(text);
  if (!match) return null;
  const fraction = match[2] ?? match[3] ?? "";
  const exponent = Number(match[4] || 0);
  if (!Number.isInteger(exponent) || Math.abs(exponent) > 64) return null;
  let coefficient = BigInt((match[1] || "0") + fraction);
  let scale = fraction.length - exponent;
  if (scale < 0) { coefficient *= 10n ** BigInt(-scale); scale = 0; }
  return { coefficient, scale };
};

const equals = (a, b) => a && b && a.coefficient * 10n ** BigInt(b.scale) === b.coefficient * 10n ** BigInt(a.scale);

// A USD amount typed as dollars, in exact cents, never rounded: { cents } (a BigInt), or { reason } for why it can't
// be: "invalid" (not a number), "precision" (more than two decimal places) or "large" (past what saves exactly).
const usdCentsParts = (value) => {
  const amount = decimalParts(value);
  if (!amount) return { reason: "invalid" };
  const scaled = amount.coefficient * 100n;
  const divisor = 10n ** BigInt(amount.scale);
  if (scaled % divisor !== 0n) return { reason: "precision" };
  const cents = scaled / divisor;
  if (cents > MAX_CENTS || !equals(amount, decimalParts(String(Number(cents) / 100)))) return { reason: "large" };
  return { cents };
};

// The invoice editor's unit-price parse, for the other invoice screens that take dollars (FF-34-R004 PR 2; the lead
// on #1670, 7903775290): { cents } as a number, or { reason }, so each screen says why in its own words. Zero is a
// valid unit price, so a screen that needs more than zero checks that itself.
export const usdCents = (value) => {
  const parsed = usdCentsParts(value);
  return parsed.reason ? parsed : { cents: Number(parsed.cents) };
};

const UNIT_PRICE_WORDS = {
  invalid: "Enter a valid unit price, including 0 for a free item.",
  precision: "Use no more than two decimal places for the USD unit price.",
  large: "This price is too large to save accurately.",
};

export const validateInvoiceDraftLine = (line) => {
  const errors = {};
  const description = line.description.trim();
  if (!description) errors.description = "Enter a description or remove this line.";
  const quantity = decimalParts(line.quantity);
  const unit = usdCentsParts(line.unit_amount);
  const quantityNumber = Number(line.quantity);
  if (!quantity || quantity.coefficient === 0n || !Number.isFinite(quantityNumber)) {
    errors.quantity = "Enter a quantity greater than zero.";
  } else if (!equals(quantity, decimalParts(String(quantityNumber)))) {
    errors.quantity = "This quantity has more precision than can be saved.";
  }
  let unitCents = null;
  if (unit.reason) errors.unit_amount = UNIT_PRICE_WORDS[unit.reason];
  else unitCents = unit.cents;
  let cents = null;
  if (!errors.quantity && !errors.unit_amount) {
    const product = quantity.coefficient * unitCents;
    const divisor = 10n ** BigInt(quantity.scale);
    if (product % divisor !== 0n) {
      errors.amount = "This line totals a fraction of a cent. Adjust the quantity or unit price; no rounding rule is configured.";
    } else {
      const exactCents = product / divisor;
      if (exactCents > MAX_CENTS || !equals({ coefficient: exactCents, scale: 2 }, decimalParts(String(Number(exactCents) / 100)))) {
        errors.amount = "This line total is too large to save accurately.";
      } else cents = Number(exactCents);
    }
  }
  return {
    errors, cents,
    item: Object.keys(errors).length ? null : {
      description, quantity: quantityNumber, unit_amount: Number(unitCents) / 100,
      ...(line.catalog_item_id ? { catalog_item_id: line.catalog_item_id } : {}),
    },
  };
};

export const invoiceDraftSubtotal = (results) => {
  if (!results.length || results.some((r) => !r.item)) return null;
  const cents = results.reduce((sum, r) => sum + BigInt(r.cents), 0n);
  if (cents > MAX_CENTS || !equals({ coefficient: cents, scale: 2 }, decimalParts(String(Number(cents) / 100)))) return null;
  return Number(cents) / 100;
};
