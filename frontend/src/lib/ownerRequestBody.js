// The care ledger's owner request. An appointment says it's for care: the server reads an appointment that doesn't say as
// a possible lesson, which a minor doesn't ask for by their own login (C103). Needs the API to accept service_type first.
export const ownerRequestBody = (type, message, contact) => ({
  request_type: type,
  message,
  preferred_contact: contact,
  ...(type === "appointment_request" ? { service_type: "care" } : {}),
});
