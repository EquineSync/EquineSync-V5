import { invoiceServicePeriod, invoiceServicePeriodText } from "./invoiceServicePeriods";
import { normalizeInvoiceForDisplay } from "./invoices";

test("omitted coverage stays unknown even when issue, due and cadence dates exist", () => {
  expect(invoiceServicePeriod({ service_from: "", service_through: "" }).fields).toEqual({});
  const invoice = { issue_date: "2026-10-17", due_date: "2026-11-01", period_key: "2026-10", items: [{ description: "Board", amount: 600 }] };
  expect(normalizeInvoiceForDisplay(invoice).lines[0].servicePeriodText).toBe("Service dates not provided");
});

test("historical null items keep the existing tolerant display behavior", () => {
  const lines = normalizeInvoiceForDisplay({ items: [null] }).lines;
  expect(lines[0]).toEqual(expect.objectContaining({ label: "Item", amount: 0, servicePeriodText: "Service dates not provided" }));
});

test("a supplied single day normalizes without mutating the raw editor input", () => {
  const value = { service_from: "2026-09-30", service_through: "" };
  expect(invoiceServicePeriod(value).fields).toEqual({ service_from: "2026-09-30", service_through: "2026-09-30" });
  expect(value.service_through).toBe("");
});

test.each([
  ["", "2026-10-02"], ["2026-10-03", "2026-10-02"], ["2026-02-29", ""],
  ["2026-09-31", ""], ["0000-01-01", ""], ["2026-10-", ""], ["2026-10-01", "2026-11-31"],
])("rejects supplied invalid range %s to %s rather than inferring missing dates", (service_from, service_through) => {
  const result = invoiceServicePeriod({ service_from, service_through });
  expect(Object.keys(result.errors).length).toBeGreaterThan(0);
  expect(result.fields).toEqual({});
});

test("valid leap-day and cross-year ranges remain calendar dates", () => {
  expect(invoiceServicePeriod({ service_from: "2024-02-29" }).errors).toEqual({});
  expect(invoiceServicePeriodText({ service_from: "2025-12-29", service_through: "2026-01-03" })).toBe("Service dates: 2025-12-29 to 2026-01-03");
});

test("line override wins over invoice default, while malformed line coverage does not silently inherit", () => {
  const invoice = { service_from: "2026-09-01", service_through: "2026-09-30", items: [
    { description: "Board", amount: 600 }, { description: "Lesson", quantity: 1, unit_amount: 50, service_from: "2026-09-18" },
    { description: "Legacy malformed", amount: 10, service_through: "2026-09-20" },
  ], total: 660 };
  const result = normalizeInvoiceForDisplay(invoice);
  expect(result.lines.map((line) => line.servicePeriodText)).toEqual([
    "Service dates: 2026-09-01 to 2026-09-30", "Service date: 2026-09-18", "Service dates unavailable",
  ]);
  expect(result.lines.map((line) => line.amount)).toEqual([600, 50, 10]);
  expect(result.total).toBe(660);
});
