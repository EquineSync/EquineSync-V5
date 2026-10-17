import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import InvoiceDocumentActions from "./InvoiceDocumentActions";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { sealRecovery } from "../lib/recoveryLifecycle";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
let click, popup, open;
const bytes = () => new Blob(["%PDF-1.7 sample"], { type: "application/pdf" });
beforeEach(() => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: { id: "payer", barn_id: "barn-a", role: "horse_owner", minor_status: "adult" } });
  URL.createObjectURL = jest.fn(() => "blob:local"); URL.revokeObjectURL = jest.fn();
  click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  popup = { close: jest.fn(), closed: false, location: { replace: jest.fn() } };
  open = jest.spyOn(window, "open").mockReturnValue(popup);
  api.get.mockResolvedValue({ data: bytes() });
});
afterEach(() => { click.mockRestore(); open.mockRestore(); });

test("render does not request a document; explicit download uses current context and no mutation", async () => {
  render(<InvoiceDocumentActions invoiceId="invoice/a" invoiceNumber="INV-0001" />);
  expect(api.get).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Download invoice PDF" }));
  await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
  expect(api.get).toHaveBeenCalledWith("/invoices/invoice%2Fa/document?download=true", {
    _expectedUser: "payer", _expectedBarn: "barn-a", responseType: "blob" });
  expect(click.mock.instances[0].download).toBe("INV-0001.pdf");
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:local");
  expect(api.post).not.toHaveBeenCalled();
});

test("view opens only a pending blank tab, then the authorized PDF; unmount revokes memory URL", async () => {
  let finish; api.get.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  const view = render(<InvoiceDocumentActions invoiceId="one" />);
  await userEvent.click(screen.getByRole("button", { name: "View / print invoice PDF" }));
  expect(open).toHaveBeenCalledWith("about:blank", "_blank");
  expect(popup.opener).toBe(null);
  expect(popup.location.replace).not.toHaveBeenCalled();
  await act(async () => finish({ data: bytes() }));
  expect(popup.location.replace).toHaveBeenCalledWith("blob:local");
  view.unmount();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:local");
});

test("blocked popup offers download and makes no request", async () => {
  open.mockReturnValue(null);
  render(<InvoiceDocumentActions invoiceId="one" />);
  await userEvent.click(screen.getByRole("button", { name: "View / print invoice PDF" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("use Download invoice PDF");
  expect(api.get).not.toHaveBeenCalled();
});

test.each(["actor", "barn", "minor", "source", "seal", "unmount"])("late private PDF cannot be exposed after %s change", async (change) => {
  let finish; api.get.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  const view = render(<InvoiceDocumentActions invoiceId="one" />);
  await userEvent.click(screen.getByRole("button", { name: "View / print invoice PDF" }));
  if (change === "seal") await act(() => sealRecovery());
  else if (change === "unmount") view.unmount();
  else {
    const user = { id: "payer", barn_id: "barn-a", role: "horse_owner", minor_status: "adult" };
    if (change === "actor") user.id = "other";
    if (change === "barn") user.barn_id = "other";
    if (change === "minor") user.minor_status = "minor_13_to_17";
    useAuth.mockReturnValue({ user });
    view.rerender(<InvoiceDocumentActions invoiceId={change === "source" ? "two" : "one"} />);
  }
  await act(async () => finish({ data: bytes() }));
  expect(URL.createObjectURL).not.toHaveBeenCalled();
  expect(popup.location.replace).not.toHaveBeenCalled();
  expect(popup.close).toHaveBeenCalled();
});

test.each([401, 403, 404, 409, 500])("denied/unavailable %s never renders private server errors or a PDF", async (status) => {
  api.get.mockRejectedValue({ response: { status, data: { detail: "private payer@example.invalid amount 9999" } } });
  render(<InvoiceDocumentActions invoiceId="one" />);
  await userEvent.click(screen.getByRole("button", { name: "View / print invoice PDF" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("document is unavailable");
  expect(document.body).not.toHaveTextContent(/payer@example|9999/);
  expect(popup.close).toHaveBeenCalled();
  expect(URL.createObjectURL).not.toHaveBeenCalled();
});

test("unexpected or empty response is not exported and pending action is single flight", async () => {
  let finish; api.get.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  render(<InvoiceDocumentActions invoiceId="one" />);
  await userEvent.click(screen.getByRole("button", { name: "Download invoice PDF" }));
  expect(screen.getByRole("button", { name: "View / print invoice PDF" })).toBeDisabled();
  await act(async () => finish({ data: new Blob(["private error"], { type: "text/html" }) }));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(click).not.toHaveBeenCalled();
  expect(api.get).toHaveBeenCalledTimes(1);
});
