// FF-07-R009 (h): a share that was sent does not stay behind as a private draft. Once the create is recorded the panel's
// editor completes its saved copy and opens empty, so nothing refills the share form later (after a sign-out, say) and
// no kept copy can send the same share again. Ending access does the same when nothing else is typed; with another form
// typed the panel's one copy is kept for it, with the reason End Access sent cleared from it (FF-39-R001).
// The real care editor runs here; only the saved-copy store and the API are stand-ins.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { api } from "../lib/api";
import HorseLedgerAccessPanel from "./HorseLedgerAccessPanel";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-1", role: "horse_owner", barn_id: "barn" } }) }));
jest.mock("./PrivacyNudge", () => () => null);
jest.mock("./CareEditorStatus", () => () => null);
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));

const REVIEW = {
  recipient: { user_id: "vet-1", full_name: "Vic", role: "veterinarian", has_account: true },
  category: "provider", category_label: "Provider", purpose: "Pre-purchase exam", redactions: [], redacted_fields: [],
  ends_at: null, duration: "open-ended", limitations: [], projection: { sections: {} },
  projection_version: "lpv1:abc", generated_at: "2026-11-01T06:00:00Z",
};
const GRANT = { id: "g1", status: "active", category: "provider", grantee_name: "Pat", granted_by_me: true };
let options, preserve, complete;
const lastPreserved = () => preserve.mock.calls[preserve.mock.calls.length - 1][0];

beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  preserve = jest.fn().mockResolvedValue(true); complete = jest.fn().mockResolvedValue(true);
  useProtectedDraft.mockReset().mockImplementation((value) => { options = value; return { ready: true, preserve, complete, guardLeave: (action) => action() }; });
  api.get.mockReset().mockImplementation((path) => Promise.resolve({ data: path.startsWith("/editor-sources/")
    ? { source_version: "source-1" }
    : { items: [GRANT], viewer_role: "owner", owner_controls: true, people_shown: true, listing: "not_listed", no_hide_rule: "No hiding care.",
        categories: [{ key: "provider", label: "Provider", allowed_now: true, grantee_roles: ["veterinarian"] }], redactions: [] } }));
  api.post.mockReset().mockImplementation((path, body) => {
    if (path.endsWith("/ledger-access/review")) return Promise.resolve({ data: REVIEW });
    const action = path.split("/").pop();
    return Promise.resolve({ data: { state: "completed", adapter: "care_editor_access_ledger", action, request_id: body.request_id,
      result: { status: "active" } } });
  });
});
const commands = () => api.post.mock.calls.filter(([path]) => path.startsWith("/editor-commands/"));

test("a recorded share completes the saved copy, so nothing of it is kept to refill the form", async () => {
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-grant-open"));
  await userEvent.type(screen.getByTestId("ledger-grant-target"), "vet-1");
  await userEvent.type(screen.getByTestId("ledger-grant-purpose"), "Pre-purchase exam");
  await userEvent.click(screen.getByTestId("ledger-grant-review"));
  await waitFor(() => expect(screen.getByTestId("ledger-grant-submit")).not.toBeDisabled());
  await userEvent.click(screen.getByTestId("ledger-grant-submit"));
  await waitFor(() => expect(commands()).toHaveLength(1));
  expect(commands()[0][0]).toBe("/editor-commands/care_editor_access_ledger/create");
  await waitFor(() => expect(complete).toHaveBeenCalledTimes(1));
  // The only copy saved is the one held while the share was sent, and it is completed after that: a later visit has
  // no copy to refill the form from.
  expect(preserve).toHaveBeenCalledTimes(1);
  expect(preserve.mock.calls[0][0].pendingCreate).toEqual(expect.objectContaining({ action: "create" }));
  expect(complete.mock.invocationCallOrder[0]).toBeGreaterThan(preserve.mock.invocationCallOrder[0]);
  expect(options.dirty).toBe(false);   // nothing is left to keep when the person leaves
  expect(options.value.submittedAction).toBeNull();
  // The panel clears its own share form after a share as before, and the editor's empty form agrees with it.
  await waitFor(() => expect(screen.queryByTestId("ledger-grant-target")).toBeNull());
  await userEvent.click(screen.getByTestId("ledger-grant-open"));
  expect(screen.getByTestId("ledger-grant-target")).toHaveValue("");
  expect(screen.getByTestId("ledger-grant-purpose")).toHaveValue("");
});

test("ending access with nothing else typed completes the saved copy, so its reason is not kept to come back", async () => {
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-grant-revoke-g1"));
  await userEvent.type(screen.getByTestId("ledger-revoke-reason"), "Exam finished");
  await waitFor(() => expect(screen.getByTestId("ledger-revoke-confirm")).not.toBeDisabled());
  await userEvent.click(screen.getByTestId("ledger-revoke-confirm"));
  await waitFor(() => expect(commands()).toHaveLength(1));
  expect(commands()[0][0]).toBe("/editor-commands/care_editor_access_ledger/revoke");
  await waitFor(() => expect(complete).toHaveBeenCalledTimes(1));
  // The only copy saved is the one held while End Access was sent; once it is recorded that copy is completed rather
  // than written again without the reason, so a reload has no reason or row to bring back.
  expect(preserve).toHaveBeenCalledTimes(1);
  expect(preserve.mock.calls[0][0].pendingCreate).toEqual(expect.objectContaining({ action: "revoke" }));
  expect(complete.mock.invocationCallOrder[0]).toBeGreaterThan(preserve.mock.invocationCallOrder[0]);
  await waitFor(() => expect(options.value.form.revokeReason).toBe(""));
  expect(options.value.form.revokeFor).toBeNull();
  expect(options.value.submittedAction).toBeNull();
  expect(options.dirty).toBe(false);
  expect(screen.queryByTestId("ledger-revoke-reason")).toBeNull();
});

test("ending access while a share is typed keeps the copy for the share, with nothing of End Access in it", async () => {
  render(<HorseLedgerAccessPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("ledger-grant-open"));
  await userEvent.type(screen.getByTestId("ledger-grant-target"), "vet-1");
  await userEvent.click(screen.getByTestId("ledger-grant-revoke-g1"));
  await userEvent.type(screen.getByTestId("ledger-revoke-reason"), "Exam finished");
  await waitFor(() => expect(screen.getByTestId("ledger-revoke-confirm")).not.toBeDisabled());
  await userEvent.click(screen.getByTestId("ledger-revoke-confirm"));
  await waitFor(() => expect(commands()).toHaveLength(1));
  await waitFor(() => expect(lastPreserved()).toEqual(expect.objectContaining({ pendingCreate: null })));
  expect(complete).not.toHaveBeenCalled();   // the share still typed is kept
  expect(lastPreserved().form.grant.target).toBe("vet-1");
  await waitFor(() => expect(options.value.form.revokeReason).toBe(""));
  expect(options.value.form.revokeFor).toBeNull();
  expect(options.value.form.grant.target).toBe("vet-1");
  expect(screen.getByTestId("ledger-grant-target")).toHaveValue("vet-1");
});
