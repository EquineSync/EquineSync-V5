import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

// FF-30-R004: My Documents grouped by the barn that issued each request (COMMS_FEATURES=owner_document_contexts).
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: value => `date(${value})` }));
import { api } from "../lib/api";
import OwnerDocuments from "./OwnerDocuments";

const BARNS = [{ barn_id: "home", name: "Home Farm", active: true }, { barn_id: "west", name: "West Stables", active: false },
  { barn_id: "empty", name: "Quiet Barn", active: false }];
const doc = (id, barn, extra = {}) => ({ id, kind: "document_request", display_name: `Agreement ${id}`, status: "sent",
  document_type: "boarding_facility_services_agreement", barn_id: barn, barn_name: barn, created_at: "2026-11-01", ...extra });

function wire(data) {
  api.get.mockImplementation(url => {
    if (url === "/owner-portal/documents") return Promise.resolve({ data: { live_signing_enabled: false, ...data } });
    if (url.endsWith("/sent-text")) return Promise.resolve({ data: { request_id: "w1", title: "T", version: 1, sha256: "ab", text: "x" } });
    return Promise.reject(new Error(`unexpected ${url}`));
  });
}
const show = async () => { await act(async () => { render(<OwnerDocuments />); }); };
const card = id => screen.getByTestId(`owner-document-card-${id}`);

beforeEach(() => jest.clearAllMocks());

test("each barn's requests sit under that barn, the active barn first, and a barn with none is left out", async () => {
  wire({ contexts: true, barns: BARNS, documents: [doc("w1", "west"), doc("h1", "home"), doc("h2", "home")] });
  await show();
  const sections = screen.getAllByRole("region");
  expect(sections.map(section => within(section).getByRole("heading", { level: 2 }).textContent)).toEqual(
    ["Home Farm", "West Stables"]);
  expect(within(sections[0]).getByText("The barn you're working in")).toBeInTheDocument();
  expect(within(sections[1]).queryByText("The barn you're working in")).toBeNull();
  expect(screen.getByRole("region", { name: "West Stables" })).toBe(sections[1]);
  expect(within(sections[0]).getAllByTestId(/^owner-document-card-/).map(el => el.dataset.testid)).toEqual(
    ["owner-document-card-h1", "owner-document-card-h2"]);
  expect(within(sections[1]).getByTestId("owner-document-card-w1")).toBeInTheDocument();
  for (const title of ["Agreement h1", "Agreement h2"]) expect(within(sections[0]).getByText(title)).toBeInTheDocument();
  expect(within(sections[1]).getByText("Agreement w1")).toBeInTheDocument();
  expect(within(sections[1]).queryByText("Agreement h1")).toBeNull();
  expect(screen.queryByText("Quiet Barn")).toBeNull();
  expect(screen.getByText(/grouped by the barn that asked/)).toBeInTheDocument();
});

test("a card says why it was asked for, who asked, when it's due and when it expires, apart", async () => {
  wire({ contexts: true, barns: BARNS, documents: [
    doc("h1", "home", { purpose: "Winter board", requested_by_name: "Mia Manager", due_at: "2026-11-20", expires_at: "2026-12-01" }),
    doc("h2", "home"),
  ] });
  await show();
  const full = within(card("h1"));
  const value = label => full.getByText(label).nextSibling.textContent;
  expect(value("Purpose")).toBe("Winter board");
  expect(value("Asked by")).toBe("Mia Manager");
  expect(value("Due")).toBe("date(2026-11-20)");
  expect(value("Expires")).toBe("date(2026-12-01)");
  expect(value("Requested")).toBe("date(2026-11-01)");
  const bare = within(card("h2"));
  for (const label of ["Purpose", "Asked by", "Due", "Expires"]) expect(bare.queryByText(label)).toBeNull();
});

test("switched off, the list is one barn's, ungrouped, with nothing new on a card", async () => {
  wire({ documents: [doc("h1", undefined, { purpose: "Winter board", due_at: "2026-11-20", requested_by_name: "Mia" })] });
  await show();
  expect(screen.queryAllByRole("region")).toHaveLength(0);
  for (const label of ["Purpose", "Asked by", "Due", "Requested"]) expect(screen.queryByText(label)).toBeNull();
  expect(screen.getByText(/These are the documents your barn has shared with you\./)).toBeInTheDocument();
});

test("opening the sent text on another barn's card names that barn", async () => {
  wire({ contexts: true, barns: BARNS, documents: [doc("w1", "west", { sent_text_available: true })] });
  await show();
  await act(async () => { fireEvent.click(within(card("w1")).getByRole("button", { name: "Read the agreement you were sent" })); });
  expect(api.get).toHaveBeenCalledWith("/owner-portal/documents/w1/sent-text", { params: { barn_id: "west" } });
});

test("barns left out because they aren't open to the person are counted, never named", async () => {
  wire({ contexts: true, barns: BARNS.slice(0, 1), withheld_barns: 1, documents: [doc("h1", "home")] });
  await show();
  expect(screen.getByTestId("owner-documents-withheld").textContent).toBe(
    "One of your barns isn't available to you right now, so its documents aren't shown.");
});

test("two barns left out read as a number, and none left out says nothing", async () => {
  wire({ contexts: true, barns: BARNS.slice(0, 1), withheld_barns: 2, documents: [] });
  await show();
  expect(screen.getByTestId("owner-documents-withheld").textContent).toBe(
    "2 of your barns aren't available to you right now, so their documents aren't shown.");
  jest.clearAllMocks();
  document.body.innerHTML = "";
  wire({ contexts: true, barns: BARNS, withheld_barns: 0, documents: [doc("h1", "home")] });
  await show();
  expect(screen.queryByTestId("owner-documents-withheld")).toBeNull();
});

test("switched off, a stray count is not shown", async () => {
  wire({ withheld_barns: 3, documents: [doc("h1", undefined)] });
  await show();
  expect(screen.queryByTestId("owner-documents-withheld")).toBeNull();
});
