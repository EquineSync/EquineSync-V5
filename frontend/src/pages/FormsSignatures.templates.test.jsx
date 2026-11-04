import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => String(value || "") }));
jest.mock("../components/AgreementTextCard", () => ({ template }) => <div data-testid="agreement-text">{template.id}</div>);
jest.mock("../components/QuickAddSheet", () => () => null);
import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

const template = n => ({ id: `t${n}`, display_name: `Template ${n}`, document_type: "boarding", status: "draft" });
function wire(count) {
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates: Array.from({ length: count }, (_, i) => template(i + 1)) } });
    if (url === "/document-signatures/requests") return Promise.resolve({ data: { requests: [] } });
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
  fireEvent.click(screen.getByRole("button", { name: "Show fewer" }));
  expect(screen.getAllByTestId("agreement-text")).toHaveLength(5);
});

test("five templates or fewer need no button", async () => {
  wire(5);
  await show();
  expect(screen.getAllByTestId("agreement-text")).toHaveLength(5);
  expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
});
