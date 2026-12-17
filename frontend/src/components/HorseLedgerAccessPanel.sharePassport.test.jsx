// FF-07-R009 with the lead's L1 (22 Nov): the existing reviewed share is "Share Passport", and its last button says
// "Share with [recipient]" (founder 13a, 2026-11-09T01:54:27Z), after the person has seen what that person receives.
// A page may open it straight away (a Share Passport link), and is told whether this person can share at all.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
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
  ends_at: null, duration: "open-ended", limitations: [], projection: { sections: {} },
  projection_version: "lpv1:abc", generated_at: "2026-11-01T06:00:00Z",
};
const OWNER_READ = { items: [], viewer_role: "owner", owner_controls: true, listing: "not_listed", no_hide_rule: "No hiding care.",
  categories: [{ key: "provider", label: "Provider", allowed_now: true, grantee_roles: ["veterinarian"] }], redactions: [] };

beforeEach(() => {
  jest.clearAllMocks();
  mockExecute.mockReset();
  api.post.mockResolvedValue({ data: REVIEW });
  api.get.mockResolvedValue({ data: OWNER_READ });
});

test("the reviewed share is offered as Share Passport, and its last button names the person it is for", async () => {
  render(<HorseLedgerAccessPanel horseId="h1" />);
  const open = await screen.findByTestId("ledger-grant-open");
  expect(open).toHaveTextContent("Share Passport");
  await userEvent.click(open);
  await userEvent.type(screen.getByTestId("ledger-grant-target"), "vet-1");
  await userEvent.type(screen.getByTestId("ledger-grant-purpose"), "Pre-purchase exam");
  expect(screen.getByTestId("ledger-grant-review")).toHaveTextContent("Review");
  await userEvent.click(screen.getByTestId("ledger-grant-review"));
  await screen.findByTestId("ledger-share-review");
  expect(screen.getByTestId("ledger-grant-submit")).toHaveTextContent("Share with Vic");
});

test("someone with no account yet is named by the email it goes to", async () => {
  api.post.mockResolvedValue({ data: { ...REVIEW, recipient: { email: "dr.lee@example.test", has_account: false, note: "n" } } });
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-grant-open"));
  await userEvent.type(screen.getByTestId("ledger-grant-target"), "dr.lee@example.test");
  await userEvent.type(screen.getByTestId("ledger-grant-purpose"), "Pre-purchase exam");
  await userEvent.click(screen.getByTestId("ledger-grant-review"));
  expect(await screen.findByTestId("ledger-grant-submit")).toHaveTextContent("Share with dr.lee@example.test");
});

test("a Share Passport link opens the share straight away, for someone who can share, and the page is told so", async () => {
  const canShare = jest.fn();
  render(<HorseLedgerAccessPanel horseId="h1" startShare="nav-1" onCanShare={canShare} />);
  expect(await screen.findByTestId("ledger-grant-form")).toHaveAttribute("id", "share-passport");
  await waitFor(() => expect(canShare).toHaveBeenLastCalledWith(true));
});

test("someone who can't share gets no share form from the link, and the page is told they can't", async () => {
  api.get.mockResolvedValue({ data: { ...OWNER_READ, viewer_role: null, owner_controls: false } });
  const canShare = jest.fn();
  render(<HorseLedgerAccessPanel horseId="h1" startShare="nav-1" onCanShare={canShare} />);
  await screen.findByTestId("horse-ledger-access-panel");
  expect(screen.queryByTestId("ledger-grant-form")).toBeNull();
  expect(screen.queryByTestId("ledger-grant-open")).toBeNull();
  await waitFor(() => expect(canShare).toHaveBeenLastCalledWith(false));
});

test("a refused read tells the page this person can't share", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const canShare = jest.fn();
  render(<HorseLedgerAccessPanel horseId="h1" onCanShare={canShare} />);
  await waitFor(() => expect(canShare).toHaveBeenLastCalledWith(false));
});

test("where the page asks to be told of failures, a failed first read says it couldn't be loaded", async () => {
  const { toast } = require("sonner");
  api.get.mockRejectedValue({ response: { status: 503 } });
  render(<HorseLedgerAccessPanel horseId="h1" showFailure />);
  expect(await screen.findByTestId("horse-ledger-access-failed")).toBeInTheDocument();
  expect(toast.error).not.toHaveBeenCalled();
});

test("following the Share Passport link again reopens a share that was closed", async () => {
  const { rerender } = render(<HorseLedgerAccessPanel horseId="h1" startShare="nav-1" />);
  await screen.findByTestId("ledger-grant-form");
  await userEvent.click(screen.getByTestId("ledger-grant-open"));   // Close
  expect(screen.queryByTestId("ledger-grant-form")).toBeNull();
  rerender(<HorseLedgerAccessPanel horseId="h1" startShare="nav-2" />);
  expect(await screen.findByTestId("ledger-grant-form")).toBeInTheDocument();
});

test("a later refusal (the access was ended) tells the page this person can no longer share", async () => {
  const canShare = jest.fn();
  const { rerender } = render(<HorseLedgerAccessPanel horseId="h1" onCanShare={canShare} />);
  await waitFor(() => expect(canShare).toHaveBeenLastCalledWith(true));
  api.get.mockRejectedValue({ response: { status: 403 } });
  rerender(<HorseLedgerAccessPanel horseId="h1" onCanShare={canShare} showFailure />);   // a new read of the panel
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  await waitFor(() => expect(canShare).toHaveBeenLastCalledWith(false));
});

test("a replacement panel whose first read fails says at once that this person can't share", async () => {
  const canShare = jest.fn();
  const { rerender } = render(<HorseLedgerAccessPanel key="read-1" horseId="h1" onCanShare={canShare} />);
  await waitFor(() => expect(canShare).toHaveBeenLastCalledWith(true));
  api.get.mockRejectedValue({ response: { status: 503 } });
  rerender(<HorseLedgerAccessPanel key="read-2" horseId="h1" onCanShare={canShare} />);   // the page read access again
  await waitFor(() => expect(canShare).toHaveBeenLastCalledWith(false));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  expect(canShare).toHaveBeenLastCalledWith(false);
});

test("the share's landing target is reported only once the share is there", async () => {
  const landedOn = [];   // what carries the anchor each time the panel says there is something to land on
  const target = jest.fn((there) => { if (there) landedOn.push(document.getElementById("share-passport")?.tagName); });
  render(<HorseLedgerAccessPanel horseId="h1" startShare="nav-1" onShareTarget={target} />);
  expect(target).toHaveBeenCalledWith(false);
  await waitFor(() => expect(target).toHaveBeenLastCalledWith("share"));
  expect(landedOn[0]).toBe("FORM");
  expect(document.getElementById("share-passport")).toBe(screen.getByTestId("ledger-grant-form"));
});

test("a refused share still has something to land on: the refusal", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const target = jest.fn();
  render(<HorseLedgerAccessPanel horseId="h1" startShare="nav-1" showUnavailable onShareTarget={target} />);
  const refusal = await screen.findByTestId("horse-ledger-access-unavailable");
  expect(refusal).toHaveAttribute("id", "share-passport");
  await waitFor(() => expect(target).toHaveBeenLastCalledWith("refused"));
});

test("someone who can't share, sent to the share, lands on the ledger access panel itself", async () => {
  api.get.mockResolvedValue({ data: { ...OWNER_READ, viewer_role: null, owner_controls: false } });
  const target = jest.fn();
  render(<HorseLedgerAccessPanel horseId="h1" startShare="nav-1" onShareTarget={target} />);
  expect(await screen.findByTestId("horse-ledger-access-panel")).toHaveAttribute("id", "share-passport");
  await waitFor(() => expect(target).toHaveBeenLastCalledWith("panel"));
});

test("a share the page already opened for this link isn't opened again by a new panel (one remounted after a handover)", async () => {
  render(<HorseLedgerAccessPanel horseId="h1" startShare="nav-1" shareOpened />);
  await screen.findByTestId("ledger-grant-open");
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });   // past the panel's own effects
  expect(screen.getByTestId("ledger-grant-open")).toHaveTextContent("Share Passport");   // closed: its own button
  expect(screen.queryByTestId("ledger-grant-form")).toBeNull();
});

test("someone who can read the access but not share, sent to the share, is told sharing isn't available to them", async () => {
  api.get.mockResolvedValue({ data: { ...OWNER_READ, people_shown: false } });
  const { unmount } = render(<HorseLedgerAccessPanel horseId="h1" startShare="nav-1" />);
  expect(await screen.findByTestId("horse-ledger-share-unavailable")).toHaveTextContent("Sharing this horse isn't available to you.");
  expect(screen.getByTestId("horse-ledger-access-panel")).toHaveAttribute("id", "share-passport");
  unmount();
  render(<HorseLedgerAccessPanel horseId="h1" />);   // without the link, nothing new is said
  await screen.findByTestId("horse-ledger-access-panel");
  expect(screen.queryByTestId("horse-ledger-share-unavailable")).toBeNull();
});

test("a failed first read is a landing target of its own, and Try again opens the share and says so", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 503 } }).mockResolvedValue({ data: OWNER_READ });
  const target = jest.fn();
  render(<HorseLedgerAccessPanel horseId="h1" startShare="nav-1" showFailure onShareTarget={target} />);
  expect(await screen.findByTestId("horse-ledger-access-failed")).toHaveAttribute("id", "share-passport");
  await waitFor(() => expect(target).toHaveBeenLastCalledWith("failed"));
  await userEvent.click(screen.getByText("Try again"));
  expect(await screen.findByTestId("ledger-grant-form")).toHaveAttribute("id", "share-passport");
  await waitFor(() => expect(target).toHaveBeenLastCalledWith("share"));
});

test("a re-read that fails after a save tells the page this person can't share for now, and a good read gives it back", async () => {
  mockExecute.mockResolvedValue({ data: {} });
  const read = { ...OWNER_READ, listing: { state: "not_listed" }, listing_states: ["not_listed", "for_sale"] };
  let reads = 0;
  api.get.mockImplementation((url) => {
    if (!url.endsWith("/ledger-access")) return Promise.resolve({ data: { items: [] } });
    reads += 1;
    return reads === 2 ? Promise.reject({ response: { status: 503 } }) : Promise.resolve({ data: read });
  });
  const canShare = jest.fn();
  render(<HorseLedgerAccessPanel horseId="h1" onCanShare={canShare} />);
  await waitFor(() => expect(canShare).toHaveBeenLastCalledWith(true));
  await userEvent.selectOptions(await screen.findByTestId("horse-listing-select"), "for_sale");
  await userEvent.click(screen.getByText("Save listing"));   // saved; the read after it fails
  await waitFor(() => expect(canShare).toHaveBeenLastCalledWith(false));
  expect(screen.getByTestId("ledger-grant-open")).toBeInTheDocument();   // the list on screen stays, as before
  await userEvent.click(screen.getByText("Save listing"));   // saved again; this read comes back
  await waitFor(() => expect(canShare).toHaveBeenLastCalledWith(true));
});
