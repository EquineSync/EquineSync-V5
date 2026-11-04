import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => String(value || "") }));
// Holds what's typed, as the real card does, so a card that unmounts loses it here too.
jest.mock("../components/AgreementTextCard", () => ({ template }) => <input data-testid="agreement-text" aria-label={template.id} />);
jest.mock("../components/QuickAddSheet", () => () => null);
import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

const template = n => ({ id: `t${n}`, display_name: `Template ${n}`, document_type: "boarding", status: "draft" });
function wire(count, requests = 0) {
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates: Array.from({ length: count }, (_, i) => template(i + 1)) } });
    if (url === "/document-signatures/requests") return Promise.resolve({ data: { requests: Array.from({ length: requests }, (_, i) => ({ id: `r${i + 1}`, display_name: `Request ${i + 1}`, status: "sent" })) } });
    if (url === "/document-signatures/document-types") return Promise.resolve({ data: { document_types: {} } });
    if (url === "/document-signatures/providers") return Promise.resolve({ data: {} });
    return Promise.resolve({ data: { records: [] } });
  });
}
const show = async () => { await act(async () => { render(<FormsSignatures />); }); };

beforeEach(() => jest.clearAllMocks());

test("every template's agreement text can be reached, not only the first five", async () => {
  wire(7);
  await show();
  expect(screen.getAllByTestId("agreement-text")).toHaveLength(5);
  fireEvent.click(screen.getByRole("button", { name: "Show all 7" }));
  expect(screen.getAllByTestId("agreement-text")).toHaveLength(7);
});

test("agreement text being written stays: once open, the list doesn't close", async () => {
  wire(7);
  await show();
  fireEvent.click(screen.getByRole("button", { name: "Show all 7" }));
  fireEvent.change(screen.getByLabelText("t7"), { target: { value: "Unsaved words" } });
  expect(screen.queryByRole("button", { name: /Show (fewer|all)/ })).toBeNull();
  expect(screen.getByLabelText("t7")).toHaveValue("Unsaved words");
});

test("every request can be reached too", async () => {
  wire(1, 7);
  await show();
  expect(screen.queryByText("Request 7")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show all 7 requests" }));
  expect(screen.getByText("Request 7")).toBeInTheDocument();
});

test("five templates or fewer need no button", async () => {
  wire(5);
  await show();
  expect(screen.getAllByTestId("agreement-text")).toHaveLength(5);
  expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
});
