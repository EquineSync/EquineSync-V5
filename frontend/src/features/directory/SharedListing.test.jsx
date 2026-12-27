// FF-27 D5 (PROVIDER_FEATURES=directory_shares): Share on each directory result, for someone search says can_share to;
// and the card a message shows for the listing it shares (core/directory_shares.card), as the server reads it now.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import ProviderDirectory from "./ProviderDirectory";
import SharedListingCard, { HIDDEN_WORDS, sharedFromLink, shareHref } from "./SharedListing";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn-a" }, fmtDate: (d) => `date:${d}` }));
let mockUser = { id: "u1", role: "barn_manager", barn_id: "barn-a" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockContext = { capture: () => () => true, requestConfig: {} };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const LID = "pls_0123456789abcdef01234567";
const ORDERING = { explanation: "Every listing that matches the filters is shown in the same alphabetical order of its display name." };
const item = { listing_id: LID, category: "vet", display_name: "Avery Equine Vet", services: ["Lameness exams"] };
const search = (over = {}) => ({ data: { items: [item], ordering: ORDERING, filters: { category: null, state: null }, next: null, ...over } });

function Landed() {
  const location = useLocation();
  return <output data-testid="landed">{JSON.stringify({ at: location.pathname + location.search, state: location.state })}</output>;
}
const showDirectory = () => render(<MemoryRouter initialEntries={["/providers"]}><Routes>
  <Route path="/providers" element={<ProviderDirectory />} /><Route path="/messaging" element={<Landed />} /></Routes></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); mockUser = { id: "u1", role: "barn_manager", barn_id: "barn-a" }; });

test("told it can share, each result offers Share, which opens Messages with the listing", async () => {
  api.get.mockImplementation((url) => url === "/directory/providers" ? Promise.resolve(search({ can_share: true }))
    : Promise.reject({ response: { status: 404, data: { detail: "Not found" } } }));
  showDirectory();
  const share = await screen.findByTestId(`directory-share-${LID}`);
  expect(share).toHaveTextContent(/^Share$/);
  expect(share).toHaveAccessibleName("Share Avery Equine Vet in a message");
  expect(share).toHaveAttribute("href", `/messaging?share=${LID}`);
  fireEvent.click(share);
  const landed = JSON.parse((await screen.findByTestId("landed")).textContent);
  expect(landed).toEqual({ at: `/messaging?share=${LID}`, state: { sharedListing: item } });
});

test.each(["veterinarian", "farrier", "service_provider"])("for a provider (%s), Share opens their dashboard's message box", async (role) => {
  mockUser = { id: "p1", role };
  api.get.mockImplementation((url) => url === "/directory/providers" ? Promise.resolve(search({ can_share: true }))
    : Promise.reject({ response: { status: 404, data: { detail: "Not found" } } }));
  showDirectory();
  expect(await screen.findByTestId(`directory-share-${LID}`)).toHaveAttribute("href", `/dashboard/service-provider?share=${LID}`);
});

test.each([["absent", {}], ["false", { can_share: false }], ["a string", { can_share: "yes" }]])("not told it can share (%s), no result offers Share", async (label, over) => {
  api.get.mockImplementation((url) => url === "/directory/providers" ? Promise.resolve(search(over))
    : Promise.reject({ response: { status: 404, data: { detail: "Not found" } } }));
  showDirectory();
  await screen.findByTestId(`directory-result-${LID}`);
  expect(screen.queryByTestId(`directory-share-${LID}`)).toBeNull();
});

test("a Share link names one listing id, and its router state only when it is the same listing", () => {
  expect(shareHref(LID)).toBe(`/messaging?share=${LID}`);
  expect(shareHref(LID, "horse_owner")).toBe(`/messaging?share=${LID}`);
  expect(shareHref(LID, "farrier")).toBe(`/dashboard/service-provider?share=${LID}`);
  expect(sharedFromLink(`?share=${LID}`, { sharedListing: item })).toEqual({ listing_id: LID, listing: item });
  expect(sharedFromLink(`?share=${LID}`, { sharedListing: { ...item, listing_id: "pls_ffffffffffffffffffffffff" } })).toEqual({ listing_id: LID, listing: null });
  expect(sharedFromLink(`?share=${LID}`, null)).toEqual({ listing_id: LID, listing: null });
  for (const bad of ["", "?share=", "?share=pls_x", `?share=${LID.toUpperCase()}`, `?share=${LID}&share=${LID}`, "?share=plv_0123456789abcdef01234567"]) {
    expect(sharedFromLink(bad, { sharedListing: item })).toBeNull();
  }
});

test("a shown listing shows its name, category and the public fields it has; a hidden one its sentence", () => {
  const { rerender } = render(<SharedListingCard testid="card" value={{ state: "shown", ...item, phone: "555-0100", website: "https://avery.example" }} />);
  const card = screen.getByTestId("card");
  expect(card).toHaveTextContent("Shared Listing");
  expect(card).toHaveTextContent("Avery Equine Vet");
  expect(card).toHaveTextContent("Vet");
  expect(card).toHaveTextContent("Services: Lameness exams");
  expect(card).toHaveTextContent("Phone: 555-0100");
  expect(card).not.toHaveTextContent("Email");   // not made public: left out, never blank
  expect(screen.getByRole("link", { name: "https://avery.example" })).toHaveAttribute("rel", "noopener noreferrer");
  rerender(<SharedListingCard testid="card" value={{ state: "shown", ...item, website: "javascript:alert(1)" }} />);
  expect(screen.queryByRole("link")).toBeNull();
  rerender(<SharedListingCard testid="card" value={{ state: "hidden", message: HIDDEN_WORDS }} />);
  expect(screen.getByTestId("card")).toHaveTextContent(/^This listing is no longer in the directory\.$/);
  rerender(<SharedListingCard testid="card" value={{ state: "hidden" }} />);
  expect(screen.getByTestId("card")).toHaveTextContent(HIDDEN_WORDS);
});

const OTHERS = [["undefined", undefined], ["null", null], ["empty", {}], ["shown, unnamed", { state: "shown" }],
  ["shown, a blank name", { state: "shown", display_name: " " }], ["another state", { state: "other", display_name: "X" }]];
test.each(OTHERS)("anything else (%s) shows nothing, as from a server that never shares", async (label, value) => {
  const { container } = render(<SharedListingCard testid="card" value={value} />);
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});
