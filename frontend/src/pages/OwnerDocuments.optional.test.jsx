import React from "react";
import { act, render, screen, within } from "@testing-library/react";

// FF-30-R002 (founder 3c-1): Required and Optional apart in My Documents (COMMS_FEATURES=optional_consents).
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: value => `date(${value})` }));
import { api } from "../lib/api";
import OwnerDocuments from "./OwnerDocuments";

const doc = (id, extra = {}) => ({ id, kind: "document_request", display_name: `Agreement ${id}`, status: "sent",
  document_type: "boarding_facility_services_agreement", created_at: "2026-11-01", ...extra });
const media = (id, extra = {}) => doc(id, { document_type: "media_photo_release", display_name: "Media release",
  consent: "optional", ...extra });
const form = { id: "f1", kind: "local_acknowledgement", display_name: "Arena rules", status: "sent" };

function wire(data) {
  api.get.mockImplementation(url => {
    if (url === "/owner-portal/documents") return Promise.resolve({ data: { live_signing_enabled: false, ...data } });
    return Promise.reject(new Error(`unexpected ${url}`));
  });
}
const show = async () => { await act(async () => { render(<OwnerDocuments />); }); };
const cardIds = el => within(el).getAllByTestId(/^owner-document-card-/).map(card => card.dataset.testid);

beforeEach(() => jest.clearAllMocks());

test("switched off, one list and no Required or Optional heading, even if a row says optional", async () => {
  wire({ documents: [doc("b1"), media("m1")] });
  await show();
  expect(screen.queryByText("Required")).toBeNull();
  expect(screen.queryByText("Optional")).toBeNull();
  expect(screen.queryByText(/never holds up anything else/)).toBeNull();
  expect(cardIds(screen.getByTestId("owner-documents-list"))).toEqual(
    ["owner-document-card-b1", "owner-document-card-m1"]);
});

test("switched on, Required, Optional and Other documents are apart, as the server marks them", async () => {
  wire({ optional_consents: true, documents: [media("m1"), doc("b1", { consent: "required" }), form,
    doc("l1", { document_type: "lease_agreement", consent: "requested" })] });
  await show();
  const required = screen.getByTestId("owner-documents-required");
  const optional = screen.getByTestId("owner-documents-optional");
  const other = screen.getByTestId("owner-documents-other");
  // No barn headings in this list, so the groups are the level under the page title.
  expect(within(required).getByRole("heading", { level: 2, name: "Required" })).toBeInTheDocument();
  expect(cardIds(required)).toEqual(["owner-document-card-b1"]);
  expect(within(optional).getByRole("heading", { level: 2, name: "Optional" })).toBeInTheDocument();
  expect(cardIds(optional)).toEqual(["owner-document-card-m1"]);
  expect(within(optional).getByText("You don't have to sign these. Not signing them never holds up anything else."))
    .toBeInTheDocument();
  expect(within(other).getByRole("heading", { level: 2, name: "Other documents" })).toBeInTheDocument();
  expect(cardIds(other)).toEqual(["owner-document-card-f1", "owner-document-card-l1"]);
});

test("switched on with nothing optional, there is no Optional heading", async () => {
  wire({ optional_consents: true, documents: [doc("b1", { consent: "required" })] });
  await show();
  expect(screen.queryByTestId("owner-documents-optional")).toBeNull();
  expect(cardIds(screen.getByTestId("owner-documents-required"))).toEqual(["owner-document-card-b1"]);
});

test("switched on with barns, each barn has its own Required and Optional", async () => {
  wire({ optional_consents: true, contexts: true,
    barns: [{ barn_id: "home", name: "Home Farm", active: true }, { barn_id: "west", name: "West Stables", active: false }],
    documents: [media("m1", { barn_id: "home" }), doc("b1", { barn_id: "home", consent: "required" }),
      media("m2", { barn_id: "west" })] });
  await show();
  expect(cardIds(screen.getByTestId("owner-documents-barn-home-required"))).toEqual(["owner-document-card-b1"]);
  // Under each barn's heading the groups are one level down.
  expect(within(screen.getByTestId("owner-documents-barn-home-optional")).getByRole("heading", { level: 3, name: "Optional" }))
    .toBeInTheDocument();
  expect(cardIds(screen.getByTestId("owner-documents-barn-home-optional"))).toEqual(["owner-document-card-m1"]);
  expect(screen.queryByTestId("owner-documents-barn-west-required")).toBeNull();
  expect(cardIds(screen.getByTestId("owner-documents-barn-west-optional"))).toEqual(["owner-document-card-m2"]);
});

test("a declined optional consent is not shown in the warning colour; a declined required one still is", async () => {
  wire({ optional_consents: true, documents: [media("m1", { status: "declined" }),
    doc("b1", { consent: "required", status: "declined" })] });
  await show();
  const pill = id => within(screen.getByTestId(`owner-document-card-${id}`)).getByText("declined");
  expect(pill("m1").dataset.tone).toBe("neutral");
  expect(pill("b1").dataset.tone).toBe("critical");
});

test("an optional consent still waiting keeps its usual colour", async () => {
  wire({ optional_consents: true, documents: [media("m1", { status: "sent" })] });
  await show();
  expect(within(screen.getByTestId("owner-document-card-m1")).getByText("sent").dataset.tone).toBe("warning");
});

test("a declined optional consent is not counted as pending; a declined required one still is", async () => {
  wire({ optional_consents: true, documents: [media("m1", { status: "declined" }),
    doc("b1", { consent: "required", status: "declined" })] });
  await show();
  const metric = screen.getByText("Pending", { selector: ".label-eyebrow-muted" }).parentElement;
  expect(within(metric).getByText("1")).toBeInTheDocument();
});

test("switched off with barns, no Required or Optional headings", async () => {
  wire({ contexts: true, barns: [{ barn_id: "home", name: "Home Farm", active: true }],
    documents: [media("m1", { barn_id: "home" }), doc("b1", { barn_id: "home" })] });
  await show();
  expect(screen.queryByRole("heading", { name: "Required" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "Optional" })).toBeNull();
  expect(screen.queryByTestId("owner-documents-barn-home-optional")).toBeNull();
});
