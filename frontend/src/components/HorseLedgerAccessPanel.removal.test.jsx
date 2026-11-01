// FF-07-R006: custodian removal names people from lists, shows what approving
// would do before it is done, holds a stale request, and can end the access
// the removed custodian gave.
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

const removal = { id: "hcr_1", status: "pending_owner_approval", target_user_id: "trainer-1", target_role: "trainer",
                  target: { full_name: "Tess", role: "trainer" }, initiated_by_role: "owner", reason: "Moving on",
                  created_at: "2026-11-01" };
const panel = (extra = {}) => ({ data: {
  items: [], viewer_role: "owner", owner_controls: true, listing: { state: "not_listed" }, no_hide_rule: "x",
  categories: [], redactions: [], custodian_removals: [removal],
  custodian_candidates: { targets: [{ id: "trainer-1", full_name: "Tess", role: "trainer" }],
                          successors: [{ id: "trainer-2", full_name: "Theo", role: "trainer" }] },
  ...extra } });
const impact = (over = {}) => ({ data: {
  removal_id: "hcr_1", stale: false, stale_message: null, effect: "On approval. Their forward access ends.",
  issued_grants: [{ id: "hag_9", category: "provider", grantee: { full_name: "Vic", role: "veterinarian" } }],
  issued_grants_note: "Access they gave others stays unless you choose to end it.",
  open_tasks: [{ id: "t1", title: "Lunge" }], open_tasks_note: "These open tasks stay assigned to them.",
  trainer_handover: "The trainer assignment passes on.", ...over } });

beforeEach(() => {
  mockExecute.mockReset().mockResolvedValue({ data: { status: "approved" } });
  api.get.mockImplementation((url) => Promise.resolve(url.endsWith("/impact") ? impact() : panel()));
});

test("a removal names its custodian from a list, not a typed id", async () => {
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("custodian-removal-open"));
  const target = screen.getByTestId("custodian-removal-target");
  expect(target.tagName).toBe("SELECT");
  await userEvent.selectOptions(target, "trainer-1");
  await userEvent.type(screen.getByTestId("custodian-removal-reason"), "Moving to dressage");
  await userEvent.click(screen.getByTestId("custodian-removal-submit"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalled());
  expect(mockExecute.mock.calls[0]).toEqual(["request_removal", { target_user_id: "trainer-1",
    reason: "Moving to dressage", successor_user_id: null }]);
});

test("approving shows the impact first and can end the access the custodian gave", async () => {
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("custodian-removal-approve-hcr_1"));
  expect(await screen.findByTestId("custodian-removal-impact")).toHaveTextContent("On approval");
  expect(screen.getByTestId("custodian-removal-open-tasks")).toHaveTextContent("Lunge");
  await userEvent.click(screen.getByTestId("custodian-removal-end-hag_9"));
  await userEvent.selectOptions(screen.getByTestId("custodian-removal-successor"), "trainer-2");
  await userEvent.click(screen.getByTestId("custodian-removal-approve-confirm"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalled());
  expect(mockExecute.mock.calls[0]).toEqual(["approve_removal", { removal_id: "hcr_1", successor_user_id: "trainer-2",
    end_issued_grant_ids: ["hag_9"] }]);
});

test("a stale request says why and cannot be approved", async () => {
  api.get.mockImplementation((url) => Promise.resolve(url.endsWith("/impact")
    ? impact({ stale: true, stale_message: "This person no longer holds the role this request named." }) : panel()));
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("custodian-removal-approve-hcr_1"));
  expect(await screen.findByTestId("custodian-removal-stale")).toHaveTextContent("no longer holds");
  expect(screen.getByTestId("custodian-removal-approve-confirm")).toBeDisabled();
});

test("a proposed successor the picker cannot show is never submitted unseen", async () => {
  const { toast } = require("sonner");
  api.get.mockImplementation((url) => Promise.resolve(url.endsWith("/impact") ? impact()
    : panel({ custodian_removals: [{ ...removal, successor_user_id: "someone-elsewhere" }] })));
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("custodian-removal-approve-hcr_1"));
  await screen.findByTestId("custodian-removal-impact");
  expect(screen.getByTestId("custodian-removal-successor")).toHaveValue("");
  await userEvent.click(screen.getByTestId("custodian-removal-approve-confirm"));
  expect(mockExecute).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith("Name the new authorized party.");
});
