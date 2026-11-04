import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => String(value || "") }));
// Holds what's typed, as the real card does, so a card that unmounts loses it here too.
jest.mock("../components/AgreementTextCard", () => ({ template }) => <input data-testid="agreement-text" aria-label={template.id} />);
jest.mock("../components/QuickAddSheet", () => () => null);
import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

const template = n => ({ id: `t${n}`, display_name: `Template ${n}`, document_type: "boarding", status: "draft" });
function wire(count, requests = 0, first = 1) {
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates: Array.from({ length: count }, (_, i) => template(i + first)) } });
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
  fireEvent.click(screen.getByRole("button", { name: "Show all 7 templates" }));
  expect(screen.getAllByTestId("agreement-text")).toHaveLength(7);
});

const refresh = async () => { await act(async () => { fireEvent.click(screen.getByTestId("forms-refresh")); }); };

test("once the list is open there is nothing to close it with", async () => {
  wire(7);
  await show();
  fireEvent.click(screen.getByRole("button", { name: "Show all 7 templates" }));
  expect(within(screen.getByText("Template 1").closest("div.space-y-3")).queryAllByRole("button")).toHaveLength(0);
});

test("a newer template doesn't push out a card being written in", async () => {
  wire(5, 0, 2);
  await show();
  fireEvent.change(screen.getByLabelText("t6"), { target: { value: "Unsaved words" } });
  wire(6);   // newest first: t1 arrives at the top, and t6 falls to sixth
  await refresh();
  expect(screen.getByLabelText("t6")).toHaveValue("Unsaved words");
});

test("a reload that fails leaves every card and its words, and says so", async () => {
  wire(7);
  await show();
  fireEvent.change(screen.getByLabelText("t2"), { target: { value: "Unsaved words" } });
  api.get.mockRejectedValue(new Error("Network Error"));
  await refresh();
  expect(screen.getByLabelText("t2")).toHaveValue("Unsaved words");
  expect(screen.getByRole("alert")).toHaveTextContent("couldn't be refreshed");
});

test("every request can be reached too", async () => {
  wire(1, 7);
  await show();
  expect(screen.queryByText("Request 7")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show all 7 requests" }));
  expect(screen.getByText("Request 7")).toBeInTheDocument();
});

test("with nothing on screen to be out of date, a refused read says nothing about refreshing", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  await show();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("No document templates registered yet.")).toBeInTheDocument();
});

test("five templates or fewer need no button", async () => {
  wire(5);
  await show();
  expect(screen.getAllByTestId("agreement-text")).toHaveLength(5);
  expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
});
