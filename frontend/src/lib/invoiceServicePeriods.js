const calendarDate = (value) => {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || Number(value.slice(0, 4)) === 0) return false;
  const date = new Date(`${value}T00:00:00.000Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value;
};

// Keep raw editor input outside this normalization result so interrupted or
// invalid dates remain recoverable. Blank fields do not change legacy bodies.
export const invoiceServicePeriod = (value = {}) => {
  const from = String(value?.service_from ?? "").trim();
  const through = String(value?.service_through ?? "").trim();
  const errors = {};
  if (!from && !through) return { fields: {}, errors, provided: false };
  if (!from) errors.service_from = "Enter the service start date, or clear both dates.";
  else if (!calendarDate(from)) errors.service_from = "Enter a valid service date in YYYY-MM-DD format.";
  if (through && !calendarDate(through)) errors.service_through = "Enter a valid service date in YYYY-MM-DD format.";
  else if (through && !errors.service_from && through < from) errors.service_through = "The service end date must be on or after the start date.";
  return { fields: Object.keys(errors).length ? {} : { service_from: from, service_through: through || from }, errors, provided: true };
};

export const invoiceServicePeriodText = (line = {}, invoice = {}) => {
  const own = invoiceServicePeriod(line);
  const period = own.provided ? own : invoiceServicePeriod(invoice);
  if (!period.provided) return "Service dates not provided";
  if (Object.keys(period.errors).length) return "Service dates unavailable";
  const { service_from: from, service_through: through } = period.fields;
  return from === through ? `Service date: ${from}` : `Service dates: ${from} to ${through}`;
};
