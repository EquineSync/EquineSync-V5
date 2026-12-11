// #1888, the lead's review of 93696836 (item 7) and the B12 recheck (correction 1): a held care-plan save that is
// completed through "Check saved action" reports what happened to the owner update and clears the form, as a save
// answered directly does. The panel runs here on the real care editor hooks (useCareEditor, useRegisteredEditor), so
// the check path is the one the app takes; only the private-draft store, the session and the network are stand-ins.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { api } from "../lib/api";
import CarePlanChangesPanel from "./CarePlanChangesPanel";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn() } }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("./OwnerReadsHint", () => () => null);

const SHOWN = { body: "Care plan updated (turnout) from 2026-12-10: Bullied in the big group", reviewed_version: "v7",
  audience_user_ids: ["own"], audience: [{ id: "own", name: "Olive Owner" }] };
const TOLD = { id: "cpc_1", owner_told: true, owner_update_id: "ou_1", owner_readers: [{ id: "own", name: "Olive Owner" }] };
const OUTCOME = "Care plan changed; the owner update is published. Read by: Olive Owner";
// The first answer when the change and its owner update are committed but the update's email is not queued yet.
const DELIVERY_PENDING = { code: "owner_update_email_not_queued", publication: "committed", delivery: "pending",
  message: "The change is saved and the owner update is published, but its email is not queued yet. Use Check saved action to finish it. Do not save the change again." };

const commands = () => api.post.mock.calls.filter(([path]) => path.includes("/editor-commands/"));
const receipt = (body, state, result) => ({ state, adapter: "care_editor_plan_change", action: "save", request_id: body.request_id,
  ...(result ? { result } : {}) });

beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  jest.clearAllMocks();
  useProtectedDraft.mockImplementation(() => ({ ready: true, preserve: jest.fn().mockResolvedValue(true),
    complete: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() }));
  api.get.mockImplementation((path) => {
    if (path.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-1" } });
    if (path === "/horse-ledger/h1/care-plan-changes") return Promise.resolve({ data: { owner_view: false, changes: [] } });
    if (path.includes("/editor-commands/")) return Promise.resolve({ data: receipt(commands()[0][1], "pending") });   // the claim
    return Promise.resolve({ data: [] });
  });
});

// The first send's answer is given by `first`; the identical send after the receipt read completes with TOLD. `read`
// is what the receipt read answers: the claim still pending (an answer lost before the save finished), or, when the
// save and its owner update were committed, completed with its result (#1888, the lead's ruling on 4015cd75, item 5).
function serve(first, read = "pending") {
  api.get.mockImplementation((path) => {
    if (path.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-1" } });
    if (path === "/horse-ledger/h1/care-plan-changes") return Promise.resolve({ data: { owner_view: false, changes: [] } });
    if (path.includes("/editor-commands/")) return Promise.resolve({ data: read === "completed"
      ? receipt(commands()[0][1], "completed", TOLD) : receipt(commands()[0][1], "pending") });
    return Promise.resolve({ data: [] });
  });
  api.post.mockImplementation((path, body) => {
    if (path.endsWith("/owner-preview")) return Promise.resolve({ data: SHOWN });
    if (commands().length === 1) return first(body);
    return Promise.resolve({ data: receipt(body, "completed", TOLD) });
  });
}

async function tellTheOwner() {
  render(<CarePlanChangesPanel horseId="h1" canEdit />);
  await screen.findByTestId("care-plan-changes-empty");
  await userEvent.selectOptions(screen.getByTestId("care-plan-section"), "turnout");
  await userEvent.selectOptions(screen.getByTestId("care-plan-field"), "turnout_group");
  await userEvent.type(screen.getByTestId("care-plan-value"), "Quiet paddock");
  await userEvent.type(screen.getByTestId("care-plan-reason"), "Bullied in the big group");
  await userEvent.type(screen.getByTestId("care-plan-effective"), "2026-12-10");
  await userEvent.click(screen.getByTestId("care-plan-notify"));
  await userEvent.click(screen.getByTestId("care-plan-owner-preview"));
  await screen.findByTestId("care-plan-owner-copy");
  await waitFor(() => expect(screen.getByTestId("care-plan-submit")).toBeEnabled());
  await userEvent.click(screen.getByTestId("care-plan-submit"));
}

async function expectReportedAndCleared() {
  const { toast } = require("sonner");
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith(OUTCOME));
  expect(toast.success).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.getByTestId("care-plan-reason")).toHaveValue(""));
  expect(screen.getByTestId("care-plan-value")).toHaveValue("");
  expect(screen.getByTestId("care-plan-notify")).not.toBeChecked();
  expect(screen.queryByText("Check saved action")).not.toBeInTheDocument();
}

test("item 7: a held told save completed through Check saved action reports the owner outcome and clears the form", async () => {
  serve(() => Promise.reject(new Error("Network Error")));   // the answer is lost: the save is held
  await tellTheOwner();
  const check = await screen.findByText("Check saved action");
  expect(screen.getByTestId("care-plan-reason")).toHaveValue("Bullied in the big group");
  await userEvent.click(check);
  await expectReportedAndCleared();
  expect(commands()).toHaveLength(2);
  expect(commands()[1]).toEqual(commands()[0]);   // the identical command, once
});

test("correction 1: a save whose owner update is published but whose email is not queued says so, and Check saved action finishes it", async () => {
  // The server answers the receipt read completed: the change and its owner update were committed (#1888, item 5).
  serve(() => Promise.reject({ response: { status: 503, data: { detail: DELIVERY_PENDING } } }), "completed");
  await tellTheOwner();
  expect(await screen.findByRole("alert")).toHaveTextContent(DELIVERY_PENDING.message);
  const { toast } = require("sonner");
  expect(toast.success).not.toHaveBeenCalled();
  await userEvent.click(screen.getByText("Check saved action"));
  await expectReportedAndCleared();
  expect(commands()).toHaveLength(2);
  expect(commands()[1]).toEqual(commands()[0]);
});

// Control (passed before the change): a save answered directly reports once and clears.
test("a told save answered directly reports the owner outcome once and clears the form", async () => {
  serve((body) => Promise.resolve({ data: receipt(body, "completed", TOLD) }));
  await tellTheOwner();
  await expectReportedAndCleared();
  expect(commands()).toHaveLength(1);
});
