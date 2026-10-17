// FD-2026-10-02-43 items 6, 7 and 8: the privileges card and the horse sharing card.
import React from "react";
const mockAccessExecute = jest.fn();
const mockAccessForms = {};
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: options => {
  mockAccessForms[options.name] = options;
  return { disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, read: require("../lib/api").api.get,
    guardLeave: action => action(), execute: async (action, data) => { const result = await mockAccessExecute(action, data); if (result) await options.onSuccess?.(result.data, action); return result; }
  };
} }));
beforeEach(() => { mockAccessExecute.mockReset(); mockAccessExecute.mockResolvedValue({ data: { ok: true } }); });

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } };
});
import { api } from "../lib/api";
import BarnGrantsCard from "./BarnGrantsCard";
import HorseSharingCard from "./HorseSharingCard";

const cover = { id: "g1", kind: "lesson_cover", status: "pending", grantor_user_id: "tr-a", grantor_name: "Avery", grantee_user_id: "tr-b", grantee_name: "Blake" };

beforeEach(() => {
  api.post.mockReset(); api.post.mockResolvedValue({ data: {} });
  api.put.mockReset();
});

test("the trainer asked to cover accepts or declines; they are not shown End on their own pending offer", async () => {
  api.get.mockResolvedValue({ data: { invoice_authority: [], lesson_cover: [cover], trainers: [{ id: "tr-a", full_name: "Avery" }],
    can_grant_invoice_authority: false, can_offer_lesson_cover: true, my_invoice_authority: false } });
  render(<BarnGrantsCard user={{ id: "tr-b", role: "trainer" }} />);
  expect(await screen.findByTestId("barn-grant-g1")).toHaveTextContent("Blake may cover Avery's lessons");
  expect(screen.getByTestId("barn-grants-invoice")).toHaveTextContent("You are not named for the facility's invoices.");
  expect(screen.queryByTestId("barn-grants-invoice-grant")).not.toBeInTheDocument();
  expect(screen.queryByTestId("barn-grant-revoke-g1")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("barn-grant-accept-g1"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("accept", { grant_id: "g1" }));
});

test("management grants invoice authority to a trainer", async () => {
  api.get.mockResolvedValue({ data: { invoice_authority: [], lesson_cover: [], trainers: [{ id: "tr-a", full_name: "Avery" }],
    can_grant_invoice_authority: true, can_offer_lesson_cover: false, my_invoice_authority: true } });
  render(<BarnGrantsCard user={{ id: "mgr", role: "barn_manager" }} />);
  await userEvent.selectOptions(await screen.findByTestId("barn-grants-invoice-trainer"), "tr-a");
  await userEvent.click(screen.getByTestId("barn-grants-invoice-grant"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("invoice", { trainer_user_id: "tr-a" }));
  expect(screen.queryByTestId("barn-grants-cover-offer")).not.toBeInTheDocument();
});

test("an owner turns a sharing group on; an account with no horses sees no card", async () => {
  api.get.mockResolvedValue({ data: [{ horse_id: "h1", name: "Bella", groups: [{ key: "health", label: "Allergies, emergency notes and wellness score", shared: false }] }] });
  api.put.mockResolvedValue({ data: { horse_id: "h1", groups: [{ key: "health", label: "Allergies, emergency notes and wellness score", shared: true }] } });
  const { unmount } = render(<HorseSharingCard />);
  const box = await screen.findByTestId("horse-sharing-h1-health");
  expect(box).not.toBeChecked();
  await userEvent.click(box);
  await userEvent.click(screen.getByText("Save sharing choices"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("save", { health: true }));
  await waitFor(() => expect(screen.getByTestId("horse-sharing-h1-health")).toBeChecked());
  unmount();
  api.get.mockResolvedValue({ data: [] });
  const { container } = render(<HorseSharingCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container.querySelector('[data-testid="horse-sharing-card"]')).toBeNull();
});

test("management explicitly grants draft preparation separately and retains the selection privately", async () => {
  api.get.mockResolvedValue({ data: { invoice_authority: [], lesson_cover: [], invoice_draft_preparation: [], trainers: [], staff: [{ id: "staff-1", full_name: "Morgan" }], can_grant_invoice_draft_preparation: true } });
  render(<BarnGrantsCard user={{ id: "manager", role: "barn_manager" }} />);
  await userEvent.selectOptions(await screen.findByTestId("barn-grants-draft-staff"), "staff-1");
  expect(mockAccessForms.access_barn.form.draftStaff).toBe("staff-1");
  await userEvent.click(screen.getByTestId("barn-grants-draft-grant"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("draft", { trainer_user_id: "staff-1" }));
  expect(screen.getByTestId("barn-grants-draft")).toHaveTextContent("does not permit Send");
  expect(screen.queryByTestId("barn-grants-invoice-grant")).not.toBeInTheDocument();
});

test("only management can end an active draft-preparation grant", async () => {
  const data = { invoice_authority: [], lesson_cover: [], trainers: [], invoice_draft_preparation: [{ id: "draft-grant", kind: "invoice_draft_preparation", status: "active", grantee_user_id: "staff", grantee_name: "Morgan", grantor_name: "Manager" }], can_grant_invoice_draft_preparation: false };
  api.get.mockResolvedValue({ data });
  const result = render(<BarnGrantsCard user={{ id: "staff", role: "groom" }} />);
  expect(await screen.findByTestId("barn-grant-draft-grant")).toHaveTextContent("prepare invoice drafts only");
  expect(screen.queryByTestId("barn-grant-revoke-draft-grant")).not.toBeInTheDocument();
  result.unmount(); api.get.mockResolvedValue({ data: { ...data, can_grant_invoice_draft_preparation: true } });
  render(<BarnGrantsCard user={{ id: "manager", role: "barn_manager" }} />);
  await userEvent.click(await screen.findByTestId("barn-grant-revoke-draft-grant"));
  await waitFor(() => expect(mockAccessExecute).toHaveBeenCalledWith("revoke", { grant_id: "draft-grant" }));
});
