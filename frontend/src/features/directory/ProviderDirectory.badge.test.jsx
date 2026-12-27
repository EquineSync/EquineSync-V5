// FF-27-R002 (the founder, 24 Dec 2026): a listing's badge shows only credentials a platform reviewer checked, as
// GET /directory/providers gives them in `reviewed_credentials` (core/provider_directory.py reviewed_credentials). A
// result without the field is an older server's and shows no badge.
import React from "react";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ProviderDirectory from "./ProviderDirectory";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn-a" }, fmtDate: (d) => `date:${d}` }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "u1", role: "horse_owner", barn_id: "barn-a" } }) }));
const mockContext = { capture: () => () => true, requestConfig: {} };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const SEARCH = "/directory/providers";
const BADGE_WORDS = "A credential shows on a listing only after a platform reviewer checked it against the licensing authority. A credential a provider only claimed isn't shown.";
const item = (over = {}) => ({ listing_id: "pls_a", category: "vet", display_name: "Avery Equine Vet", ...over });
const serve = (items) => api.get.mockImplementation((url) => (url === SEARCH
  ? Promise.resolve({ data: { items, ordering: { explanation: "One order." }, filters: {}, next: null } })
  : Promise.reject({ response: { status: 404, data: { detail: "Not found" } } })));
const show = () => render(<MemoryRouter><ProviderDirectory /></MemoryRouter>);
const licence = { kind: "veterinary_license", label: "Veterinary licence", jurisdiction: "us-ky", restricted: false, expires_at: "2027-12-24" };

beforeEach(() => { jest.clearAllMocks(); });

test("R002 each reviewed credential shows as a badge, marked when restricted, and the page says what a badge means", async () => {
  serve([item({ reviewed_credentials: [licence, { ...licence, kind: "professional_license", label: "Dental certificate", jurisdiction: "us-tn", restricted: true }] }),
    item({ listing_id: "pls_b", display_name: "Bay Farrier", category: "farrier", reviewed_credentials: [] })]);
  show();
  const badges = await screen.findByTestId("directory-result-pls_a-credentials");
  expect(within(badges).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
    "Reviewed: Veterinary licence, US-KY", "Reviewed: Dental certificate, US-TN, with restrictions"]);
  expect(screen.queryByTestId("directory-result-pls_b-credentials")).toBeNull();     // no reviewed credential: no badge
  expect(screen.getByTestId("directory-badge-words")).toHaveTextContent(BADGE_WORDS);
  expect(screen.queryByText(/SYN-|licence number|evidence/i)).toBeNull();
});

test("R002 an older server's results show no badge and no badge line; a malformed badge is left out", async () => {
  serve([item()]);
  const { unmount } = show();
  await screen.findByText("Avery Equine Vet");
  expect(screen.queryByTestId("directory-result-pls_a-credentials")).toBeNull();
  expect(screen.queryByTestId("directory-badge-words")).toBeNull();
  unmount();
  serve([item({ reviewed_credentials: [null, "Verified", { kind: "veterinary_license", label: "  " }, { ...licence, jurisdiction: null }] })]);
  show();
  const badges = await screen.findByTestId("directory-result-pls_a-credentials");
  expect(within(badges).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Reviewed: Veterinary licence"]);
});
