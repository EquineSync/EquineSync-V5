import React from "react";
import { act, render, screen } from "@testing-library/react";

// FF-30-R002 (founder 3c-1): managers see which templates and requests are optional (COMMS_FEATURES=optional_consents).
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: value => `date(${value})` }));
jest.mock("../components/AgreementTextCard", () => () => null);
jest.mock("../components/QuickAddSheet", () => () => null);
import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

function wire({ templates, requests }) {
  api.get.mockImplementation(url => {
    if (url === "/document-signatures/requests") return Promise.resolve({ data: { requests } });
    if (url === "/document-signatures/templates") return Promise.resolve({ data: { templates } });
    if (url === "/document-signatures/document-types") return Promise.resolve({ data: { document_types: {} } });
    if (url === "/document-signatures/docusign-send/mode") return Promise.reject({ response: { status: 404 } });
    if (url === "/document-signatures/providers") return Promise.resolve({ data: {} });
    return Promise.resolve({ data: { records: [] } });
  });
}
const show = async () => { await act(async () => { render(<FormsSignatures />); }); };
const tpl = (id, extra = {}) => ({ id, display_name: `T ${id}`, document_type: "media_photo_release", status: "active", ...extra });
const req = (id, extra = {}) => ({ id, display_name: `R ${id}`, status: "draft", minor_status: "adult", ...extra });

beforeEach(() => jest.clearAllMocks());

test("switched on, an optional template and request say so in words; a required one says nothing", async () => {
  wire({ templates: [tpl("t-media", { consent: "optional" }), tpl("t-board", { consent: "required", document_type: "boarding" })],
    requests: [req("r-media", { consent: "optional" }), req("r-board", { consent: "required" })] });
  await show();
  expect(screen.getByTestId("document-template-optional-t-media")).toHaveTextContent("Optional: no one is required to sign this.");
  expect(screen.queryByTestId("document-template-optional-t-board")).toBeNull();
  expect(screen.getByTestId("document-request-optional-r-media")).toHaveTextContent(
    "Optional: if they say no, nothing else is held up.");
  expect(screen.queryByTestId("document-request-optional-r-board")).toBeNull();
});

test("switched off, rows carry no consent and nothing is marked optional", async () => {
  wire({ templates: [tpl("t-media")], requests: [req("r-media")] });
  await show();
  expect(screen.queryByText(/^Optional:/)).toBeNull();
});
