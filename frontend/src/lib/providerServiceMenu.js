import { formatCents } from "./subscriptionBilling";

// Words for the shapes core/provider_service_menu.py returns (FF-46-R002). Every route is 404 while
// PROVIDER_FEATURES omits `service_menu`, so each screen shows only after its own read has answered.
export const LOCATION_LABEL = { barn_visit: "Barn visit", clinic: "Clinic", mobile: "Mobile" };
export const PRICE_TYPE_LABEL = { fixed: "Fixed price", estimate: "Estimate", quote: "Quote" };
export const PRICED = ["fixed", "estimate"];   // a quote carries no amount until the provider quotes it

// How a service, or the snapshot a request keeps of it, reads its price.
export const priceLabel = (row) => {
  if (!row) return null;
  if (row.price_type === "quote") return "Price by quote";
  if (!PRICED.includes(row.price_type) || typeof row.price_cents !== "number") return null;
  return row.price_type === "estimate" ? `Estimate ${formatCents(row.price_cents)}` : `${formatCents(row.price_cents)} fixed price`;
};

// A request's state, in words. "submitted" is the one waiting state the server writes. "closed" is a waiting request
// the server ended because the guardian who sent it no longer stands for the horse's minor owner.
export const WAITING = "submitted";
export const CLIENT_STATUS = {
  submitted: ["info", "Waiting for the provider"],
  accepted: ["success", "Accepted"],
  declined: ["neutral", "Declined"],
  withdrawn: ["neutral", "Withdrawn"],
  closed: ["neutral", "Closed without an answer"],
};
export const PROVIDER_STATUS = { ...CLIENT_STATUS, submitted: ["warning", "Waiting for your answer"] };

// What a request asks for: a service as it was offered, or the client's own custom request.
export const requestTitle = (row) => row?.service?.name || row?.custom_title || "Service request";

// An unclear write: no answer, or the server failed. It is never sent again on its own.
export const unclear = (error) => !error?.response || error.response.status >= 500;
