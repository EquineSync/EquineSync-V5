// The event API accepts whole cents up to $100,000 per limit or estimate line.
export const eventDollars = cents => Math.floor(cents / 100) + "." + String(cents % 100).padStart(2, "0");
export const eventMoney = cents => "$" + eventDollars(cents);
export const dollarHelp = "Enter a dollar amount from $0.00 to $100,000.00 with at most two decimal places.";

export function eventCents(value) {
  const text = value.trim();
  if (!/^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/.test(text)) return null;
  const [dollars, fraction = ""] = text.split(".");
  const cents = Number(dollars) * 100 + Number(fraction.padEnd(2, "0"));
  return Number.isSafeInteger(cents) && cents <= 10000000 ? cents : null;
}
