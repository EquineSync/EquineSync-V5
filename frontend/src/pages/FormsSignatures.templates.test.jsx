import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => String(value || "") }));
// Holds what's typed, as the real card does, so a card that unmounts loses it here too.
jest.mock("../components/AgreementTextCard", () => ({ template }) => <input data-testid="agreement-text" aria-label={template.id} />);
jest.mock("../components/QuickAddSheet", () => ({ open, title, fields }) => open ? (
  <section role="dialog" aria-label={title}>
    {fields.find(field => field.key === "template_id")?.opts.join(", ")}
  </section>
) : null);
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
  expect(screen.getByRole("button", { name: "Request" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Request" })).not.toHaveAccessibleDescription();
});

test("every request can be reached too", async () => {
  wire(1, 7);
  await show();
  expect(screen.queryByText("Request 7")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show all 7 requests" }));
  expect(screen.getByText("Request 7")).toBeInTheDocument();
});

const requestButton = () => screen.getByRole("button", { name: "Request" });
function expectRequestExplanation(copy) {
  expect(requestButton()).toHaveAccessibleDescription(copy);
  expect(screen.getByText(copy)).toBeVisible();
}
const emptyTemplateCopy = "No document templates registered yet.";
const emptyRequestCopy = "No document requests created yet.";

function overrideRead(path, read) {
  const previous = api.get.getMockImplementation();
  api.get.mockImplementation(url => url === path ? read() : previous(url));
}

test("while document setup is pending, Request explains the wait without claiming the lists are empty", async () => {
  wire(0);
  let finishTemplates;
  overrideRead("/document-signatures/templates", () => new Promise(resolve => { finishTemplates = resolve; }));
  await show();
  expect(requestButton()).toBeDisabled();
  expectRequestExplanation("Checking for document templates…");
  expect(screen.queryByText(emptyTemplateCopy)).not.toBeInTheDocument();
  expect(screen.queryByText(emptyRequestCopy)).not.toBeInTheDocument();

  await act(async () => { finishTemplates({ data: { templates: [] } }); });
  expect(requestButton()).toBeDisabled();
  expectRequestExplanation("Register a document template before creating a request.");
  expect(screen.getByText(emptyTemplateCopy)).toBeInTheDocument();
  expect(screen.getByText(emptyRequestCopy)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

function documentError(path, status, detail) {
  return { config: { url: path }, response: { status, data: { detail } } };
}

test.each(["/document-signatures/templates", "/document-signatures/requests"])(
  "a known management refusal at %s explains access without claiming empty lists", async (path) => {
  wire(0);
  overrideRead(path, () => Promise.reject(documentError(path, 403, "Admin/Manager only")));
  await show();
  expect(requestButton()).toBeDisabled();
  expectRequestExplanation("This account can’t access document setup. Contact your barn’s management if you need a request.");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByText(emptyTemplateCopy)).not.toBeInTheDocument();
  expect(screen.queryByText(emptyRequestCopy)).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ["/document-signatures/templates", 503, "Unavailable"],
  ["/document-signatures/templates", 403, "Different policy refusal"],
  ["/document-signatures/document-types", 403, "Admin/Manager only"],
])("an ambiguous failure at %s (%s, %s) points to Refresh and recovers with a loaded template", async (path, status, detail) => {
  wire(0);
  overrideRead(path, () => Promise.reject(documentError(path, status, detail)));
  await show();
  expect(requestButton()).toBeDisabled();
  expectRequestExplanation("Document setup couldn’t be loaded. Use Refresh to try again.");
  expect(screen.queryByText(emptyTemplateCopy)).not.toBeInTheDocument();
  expect(screen.queryByText(emptyRequestCopy)).not.toBeInTheDocument();

  wire(1);
  await refresh();
  expect(requestButton()).toBeEnabled();
  expect(requestButton()).not.toHaveAccessibleDescription();
  expect(screen.getByLabelText("t1")).toBeInTheDocument();
  fireEvent.click(requestButton());
  expect(screen.getByRole("dialog", { name: "Create document request" })).toHaveTextContent("t1");
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["generic", "refused"])(
  "a known refusal wins when the %s error arrives first in the current load", async (first) => {
    const templatePath = "/document-signatures/templates";
    const typesPath = "/document-signatures/document-types";
    const genericCopy = "Document setup couldn’t be loaded. Use Refresh to try again.";
    const refusedCopy = "This account can’t access document setup. Contact your barn’s management if you need a request.";
    const reject = {};
    wire(0);
    overrideRead(templatePath, () => new Promise((_resolve, fail) => { reject.refused = fail; }));
    overrideRead(typesPath, () => new Promise((_resolve, fail) => { reject.generic = fail; }));
    const errors = {
      generic: documentError(typesPath, 503, "Unavailable"),
      refused: documentError(templatePath, 403, "Admin/Manager only"),
    };
    await show();

    await act(async () => { reject[first](errors[first]); });
    expectRequestExplanation(first === "generic" ? genericCopy : refusedCopy);
    const second = first === "generic" ? "refused" : "generic";
    await act(async () => { reject[second](errors[second]); });
    expectRequestExplanation(refusedCopy);
    expect(screen.queryByText(genericCopy)).not.toBeInTheDocument();
    expect(requestButton()).toBeDisabled();
  }
);

test("a late read cannot replace a newer successful setup or disable Request", async () => {
  const path = "/document-signatures/templates";
  wire(0);
  let refuseOldRead;
  overrideRead(path, () => new Promise((_resolve, reject) => { refuseOldRead = reject; }));
  await show();
  wire(1);
  await refresh();
  expect(requestButton()).toBeEnabled();

  await act(async () => { refuseOldRead(documentError(path, 403, "Admin/Manager only")); });
  expect(requestButton()).toBeEnabled();
  expect(requestButton()).not.toHaveAccessibleDescription();
  expect(screen.getByLabelText("t1")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("five templates or fewer need no button", async () => {
  wire(5);
  await show();
  expect(screen.getAllByTestId("agreement-text")).toHaveLength(5);
  expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
});
