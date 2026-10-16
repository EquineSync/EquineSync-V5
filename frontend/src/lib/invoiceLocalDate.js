// A new invoice starts on the person's local creation day. Keep this
// calendar value separate from UTC event timestamps and stored due dates.
export const localInvoiceDate = (clock = new Date()) => [
  clock.getFullYear(), String(clock.getMonth() + 1).padStart(2, "0"),
  String(clock.getDate()).padStart(2, "0"),
].join("-");
