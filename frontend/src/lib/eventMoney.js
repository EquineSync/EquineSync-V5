// The event API accepts whole cents up to $100,000 per limit or estimate line.
export const eventDollars = cents => Math.floor(cents / 100) + "." + String(cents % 100).padStart(2, "0");
const currency = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
export const eventMoney = cents => currency.format(cents / 100);
export const dollarHelp = "Enter a dollar amount from $0.00 to $100,000.00 with at most two decimal places.";

export function eventCents(value) {
  const text = value.trim().replace(/^\$/, "");
  if (!/^(?:(?:\d+|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d{0,2})?|\.\d{1,2})$/.test(text)) return null;
  const [dollars, fraction = ""] = text.replace(/,/g, "").split(".");
  const cents = Number(dollars) * 100 + Number(fraction.padEnd(2, "0"));
  return Number.isSafeInteger(cents) && cents <= 10000000 ? cents : null;
}
