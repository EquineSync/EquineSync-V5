// Facility aging is projected by the server from the issuance timezone basis.
// A viewer's clock or browser timezone must never classify an invoice.
export const AGING_VERSION = "facility-invoice-aging-v1";

export const invoiceAgingState = (invoice) => {
  if (!invoice || !["open", "overdue"].includes(invoice.status)) return "not_applicable";
  const aging = invoice.aging_projection;
  if (!aging || aging.version !== AGING_VERSION || aging.due_date !== invoice.due_date ||
      !["issuance_snapshot", "legacy_current_facility_setting"].includes(aging.basis) ||
      typeof aging.issuer_timezone !== "string" || !aging.issuer_timezone ||
      !["current", "due", "past_due"].includes(aging.state)) return "unavailable";
  return aging.state;
};

export const invoiceAgingText = (invoice) => {
  const state = invoiceAgingState(invoice);
  if (state === "not_applicable") return "";
  if (state === "unavailable") return "Overdue status unavailable";
  const aging = invoice.aging_projection;
  const label = { current: "Current", due: "Due today", past_due: "Past due" }[state];
  const basis = aging.basis === "issuance_snapshot" ? "timezone saved at issuance" : "current facility timezone; historical issuance timezone unavailable";
  return `${label} · ${aging.issuer_timezone} · ${basis}`;
};

export const validAgingBasis = (basis) => basis?.version === AGING_VERSION &&
  basis.basis === "current_facility_setting" && /^[a-f0-9]{64}$/.test(basis.basis_version || "") &&
  (basis.status === "unavailable" || (basis.status === "ready" && typeof basis.issuer_timezone === "string" && Boolean(basis.issuer_timezone)));

export const agingBasisText = (bases) => Array.isArray(bases) && bases.length ? [...new Set(bases.map((basis) => {
  if (!basis?.issuer_timezone) return "Facility timezone unavailable";
  return `${basis.issuer_timezone}${basis.as_of_date ? ` as of ${basis.as_of_date}` : ""} (${basis.basis === "issuance_snapshot" ? "saved at issuance" : "current facility setting; historical issuance timezone unavailable"})`;
}))].join("; ") : "Facility timezone basis unavailable";
