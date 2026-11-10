// FF-07-R002 (interim): the lease terms a grantor records on a lessee grant.
// A record only: the panel sends them with the grant or through the "terms"
// command with the version it opened, and both sides show the server's notice.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-1", role: "horse_owner" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
const mockExecute = jest.fn();
jest.mock("../hooks/useCareEditor", () => () => {
  const { api } = require("../lib/api");
  return { read: api.get, execute: mockExecute, disabled: false, busy: false, pending: false, locked: false,
           guardLeave: (action) => action() };
});

import { api } from "../lib/api";
import LeaseeGrantsPanel, { MyLeaseeAccessCard } from "./LeaseeGrantsPanel";

const NOTICE = "EquineSync records this access and the lease terms entered here.";
const OPTIONS = [{ value: "riding", label: "Riding" }, { value: "shows", label: "Shows" }];
const TERMS = { agreement_reference: "Paper lease, barn office", starts_on: "2026-11-01", permitted_uses: ["riding"],
                uses_note: "Weekends only", proposed_end_on: "2027-04-30" };
const grant = { id: "hag_1", status: "active", granted_by_role: "owner", granted_by_user_id: "owner-1",
                grantee: { full_name: "Lee", role: "rider" }, created_at: "2026-10-31", history: [],
                lease_terms: TERMS, lease_terms_version: 2 };

beforeEach(() => {
  mockExecute.mockReset().mockResolvedValue({ data: { status: "active" } });
  api.get.mockImplementation((url) => {
    if (url === "/horses/h1/leasee-grants") {
      return Promise.resolve({ data: { items: [grant], viewer_role: "owner", record_only_notice: NOTICE,
                                       permitted_use_options: OPTIONS } });
    }
    if (url === "/me/leasee-grants") {
      return Promise.resolve({ data: { items: [{ ...grant, horse: { name: "Bella" } }], record_only_notice: NOTICE,
                                       permitted_use_options: OPTIONS } });
    }
    return Promise.resolve({ data: {} });
  });
});

test("a new grant carries the lease terms and the form shows the record-only notice", async () => {
  render(<LeaseeGrantsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("leasee-grant-open"));
  expect(screen.getByTestId("leasee-record-only-notice")).toHaveTextContent(NOTICE);
  await userEvent.type(screen.getByTestId("leasee-grant-target"), "lee@x.test");
  await userEvent.type(screen.getByTestId("leasee-grant-agreement"), "Signed lease");
  await userEvent.click(screen.getByTestId("leasee-grant-use-shows"));
  await userEvent.click(screen.getByTestId("leasee-grant-submit"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalled());
  const [action, body] = mockExecute.mock.calls[0];
  expect(action).toBe("create");
  expect(body.email).toBe("lee@x.test");
  expect(body.terms).toEqual({ agreement_reference: "Signed lease", starts_on: null, permitted_uses: ["shows"],
                               uses_note: null, proposed_end_on: null });
});

test("recording terms on a grant sends the version the editor opened with", async () => {
  render(<LeaseeGrantsPanel horseId="h1" />);
  expect(await screen.findByTestId("lease-terms-summary")).toHaveTextContent("uses: Riding");
  await userEvent.click(screen.getByTestId("leasee-grant-terms-hag_1"));
  expect(screen.getByTestId("leasee-terms-agreement")).toHaveValue("Paper lease, barn office");
  await userEvent.click(screen.getByTestId("leasee-terms-use-shows"));
  await userEvent.click(screen.getByTestId("leasee-terms-save"));
  await waitFor(() => expect(mockExecute).toHaveBeenCalled());
  const [action, body] = mockExecute.mock.calls[0];
  expect(action).toBe("terms");
  expect(body).toEqual({ grant_id: "hag_1", expected_version: 2,
                         terms: { ...TERMS, permitted_uses: ["riding", "shows"] } });
});

test("the lessee's card shows the recorded terms and the notice", async () => {
  render(<MyLeaseeAccessCard />);
  expect(await screen.findByTestId("lease-terms-summary")).toHaveTextContent("Agreement: Paper lease, barn office");
  expect(screen.getByTestId("my-leasee-record-only-notice")).toHaveTextContent(NOTICE);
});

test("an end before the start is caught here, so it never becomes a held attempt", async () => {
  const { toast } = require("sonner");
  render(<LeaseeGrantsPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("leasee-grant-terms-hag_1"));
  const end = screen.getByTestId("leasee-terms-proposed-end");
  await userEvent.clear(end);
  await userEvent.type(end, "2026-10-01");
  await userEvent.click(screen.getByTestId("leasee-terms-save"));
  expect(mockExecute).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith("The proposed end cannot be before the lease starts.");
});
