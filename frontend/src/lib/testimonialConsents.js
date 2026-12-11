// FF-45-R005: words for what core/testimonial_consents.py stores (MEDIA, CHANNELS, INCENTIVES, STATUSES), shared by
// the person's card on Settings and the staff page in the admin portal.
export const MEDIUM_LABEL = { quote: "Written quote", photo: "Photo", video: "Video" };
export const CHANNEL_LABEL = { site: "Website", social: "Social media", ads: "Ads" };
export const STATUS_LABEL = {
  requested: "Waiting for a signature",
  active: "Active",
  declined: "Declined",
  revoked: "Revoked",
  withdrawn: "Withdrawn",
};

export const named = (values, labels) =>
  (Array.isArray(values) && values.length ? values.map((value) => labels[value] || value).join(", ") : "—");

// The server allows no incentive, or a non-monetary one with its disclosure; payment and credit are refused.
export const incentiveWords = (incentive) =>
  (incentive?.type === "non_monetary" ? `Non-monetary: ${incentive.disclosure || ""}` : "None");

export const detailOf = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" && detail ? detail : fallback;
};

// No answer, or a server failure: the write may or may not have happened. These routes take no request id, and a
// repeat is refused (409) once the state has moved, so the screen reloads and asks the reader to check first.
export const unclearAnswer = (error) => !error?.response || error.response.status >= 500;
