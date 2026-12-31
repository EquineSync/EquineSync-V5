// FF-46-R008: one horse's part of a provider visit, its service and its money, as routes/provider_service_closure.py
// answers them (every route 404s while PROVIDER_FEATURES omits `service_closure`, and to anyone who doesn't decide for
// the horse). The two are separate records (core/provider_service_closure.py): an unpaid invoice never reopens a
// service, and a closed service never marks an invoice paid, so this screen never derives one from the other.

const visitPath = (horseId, visitId) => `/horses/${encodeURIComponent(horseId)}/provider-visits/${encodeURIComponent(visitId)}`;
export const closurePath = (horseId, visitId) => `${visitPath(horseId, visitId)}/closure`;
export const questionPath = (horseId, visitId) => `${visitPath(horseId, visitId)}/question`;

export const MAX_QUESTION = 4000;   // core MAX_QUESTION: the server keeps this much of a question

// service.state is the visit row's own state for this horse (core/provider_visits.py).
export const SERVICE_WORDS = {
  completed: "Closed. The provider recorded the work as done.",
  unresolved: "Open. The provider recorded work still to do.",
  planned: "Open. The visit hasn't been recorded yet.",
  missed: "Open. The provider recorded the visit as missed.",
  cancelled: "Cancelled. Nothing was done on this visit.",
};

// money.state, from the invoices that name this visit alone (a void one bills nothing).
export const MONEY_WORDS = {
  not_invoiced: "No invoice names this visit.",
  open: "Unpaid.",
  processing: "A bank payment is on its way.",
  settled: "Paid.",
};

// One invoice that names this visit: its status as My Bills would say it.
export const invoiceStatus = (invoice) => {
  if (invoice?.status === "open" && ["processing", "awaiting_authorization"].includes(invoice?.settlement_status)) return "Payment on its way";
  // Any other status is not guessed at here: My Bills says what it is.
  return { open: "Unpaid", paid: "Paid", refunded: "Refunded", void: "Cancelled" }[invoice?.status] || "See My Bills";
};

// No answer at all, or the server's own failure: the question may still have been sent.
export const unclear = (err) => !err?.response || err.response.status >= 500;
