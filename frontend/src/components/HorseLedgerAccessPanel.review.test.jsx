// FF-07-R003: a ledger share is reviewed before it is issued. Review posts the
// terms; Grant access sends them with the reviewed version; any edit drops the
// review, so what is issued is always what was last reviewed.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-1", role: "horse_owner" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
const mockExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => () => {
  const { api } = require("../lib/api");
  return { read: api.get, execute: mockExecute, disabled: false, busy: false, pending: false, locked: false,
           requestConfig: {}, guardLeave: (action) => action() };
});

import { api } from "../lib/api";
import HorseLedgerAccessPanel from "./HorseLedgerAccessPanel";

const REVIEW = {
  recipient: { user_id: "vet-1", full_name: "Vic", role: "veterinarian", has_account: true },
  category: "provider", category_label: "Provider", purpose: "Pre-purchase exam", redactions: [], redacted_fields: [],
  ends_at: null, duration: "open-ended", limitations: ["No hiding care.", "Ending access cannot recall a copy."],
  projection: { sections: { medications: { shown: 2, truncated: false, cap: 200 } } },
  projection_version: "lpv1:abc", generated_at: "2026-11-01T06:00:00Z",
};

beforeEach(() => {
  mockExecute.mockReset().mockResolvedValue({ data: { status: "active" } });
  api.post.mockReset().mockResolvedValue({ data: REVIEW });
  api.get.mockImplementation(() => Promise.resolve({ data: {
    items: [], viewer_role: "owner", owner_controls: true, listing: "not_listed", no_hide_rule: "No hiding care.",
    categories: [{ key: "provider", label: "Provider", allowed_now: true, grantee_roles: ["veterinarian"] }],
    redactions: [{ key: "owner_identity", label: "Owner identity" }],
  } }));
});

async function fillAndReview() {
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-grant-open"));
  await userEvent.type(screen.getByTestId("ledger-grant-target"), "vet-1");
  await userEvent.type(screen.getByTestId("ledger-grant-purpose"), "Pre-purchase exam");
  await userEvent.click(screen.getByTestId("ledger-grant-review"));
  await screen.findByTestId("ledger-share-review");
}

test("review shows what would be issued and grant sends the reviewed version", async () => {
  await fillAndReview();
  expect(api.post).toHaveBeenCalledWith("/horses/h1/ledger-access/review",
    expect.objectContaining({ category: "provider", user_id: "vet-1", purpose: "Pre-purchase exam", ends_at: null }), {});
  expect(screen.getByTestId("ledger-share-review-duration")).toHaveTextContent("Open-ended");
  expect(screen.getByTestId("ledger-share-review-limitations")).toHaveTextContent("cannot recall");
  expect(screen.getByTestId("ledger-share-review-sections")).toHaveTextContent("Medications: 2");
  expect(mockExecute).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId("ledger-grant-submit"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalled());
  const [action, body] = mockExecute.mock.calls[0];
  expect(action).toBe("create");
  expect(body).toEqual(expect.objectContaining({ user_id: "vet-1", purpose: "Pre-purchase exam",
                                                 projection_version: "lpv1:abc" }));
});

test("any edit after the review drops it, so it must be reviewed again", async () => {
  await fillAndReview();
  await userEvent.type(screen.getByTestId("ledger-grant-purpose"), " and x-rays");
  expect(screen.queryByTestId("ledger-share-review")).toBeNull();
  expect(screen.queryByTestId("ledger-grant-submit")).toBeNull();
  expect(screen.getByTestId("ledger-grant-review")).toBeInTheDocument();
});

test("a purpose is asked for before anything is reviewed", async () => {
  const { toast } = require("sonner");
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-grant-open"));
  await userEvent.type(screen.getByTestId("ledger-grant-target"), "vet-1");
  await userEvent.click(screen.getByTestId("ledger-grant-review"));
  expect(api.post).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith("Say what this access is for.");
});

test("a review by someone other than the owner says the provider notes aren't included", async () => {
  api.post.mockReset().mockResolvedValue({ data: { ...REVIEW, projection: { sections: {
    medications: { shown: 2, truncated: false, cap: 200 },
    provider_visit_notes: { shown: 0, truncated: false, cap: 100, owner_only: true } } } } });
  await fillAndReview();
  expect(screen.getByTestId("ledger-share-review-sections")).toHaveTextContent(
    "not included (only a share from the horse's owner, or a minor owner's guardian who can share for them, includes them)");
  expect(screen.getByTestId("ledger-share-review-hidden")).toHaveTextContent("Nothing else hidden.");
});
