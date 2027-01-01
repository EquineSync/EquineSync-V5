import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
let mockActor = { id: "staff", barn_id: "barn", role: "barn_manager" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ api: { post: jest.fn(), get: jest.fn() } }));
jest.mock("../lib/writeQueue", () => ({ enqueue: jest.fn(), subscribe: () => () => {}, prepareDailyCheckKey: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
import { api } from "../lib/api";
import { enqueue } from "../lib/writeQueue";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { DailyCheckDrawer } from "./CareLedgerTab";
import { OwnerRequestDrawer } from "./OwnerCareLedger";

let recovery;
beforeEach(() => {
  mockActor = { id: "staff", barn_id: "barn", role: "barn_manager" };
  recovery = { status: "account", ready: true, update: jest.fn().mockResolvedValue(true), preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: jest.fn() };
  useProtectedDraft.mockReturnValue(recovery); enqueue.mockReset(); api.post.mockReset(); api.get.mockReset();
});
test("a failed daily-check queue handoff keeps input and never clears recovery", async () => {
  enqueue.mockImplementation(() => { throw new Error("Device storage is full"); });
  const saved = jest.fn();
  render(<DailyCheckDrawer horseId="horse" mode="new" initialType="general" onClose={jest.fn()} onSaved={saved} />);
  await userEvent.type(screen.getByTestId("daily-check-drawer-notes"), "Turnout done with substitute blanket");
  await userEvent.click(screen.getByRole("button", { name: "Record Check" }));
  await screen.findByText("Device storage is full");
  expect(screen.getByTestId("daily-check-drawer-notes")).toHaveValue("Turnout done with substitute blanket");
  expect(recovery.complete).not.toHaveBeenCalled(); expect(saved).not.toHaveBeenCalled();
  expect(useProtectedDraft).toHaveBeenLastCalledWith(expect.objectContaining({ adapter: "care_daily_check", subjectId: "horse", sourceVersion: "check_type:general" }));
  // A plain storage failure is not a command the queue already finished with: no held-check exit (#1700).
  expect(screen.queryByTestId("daily-check-held")).toBeNull();
});
// FF-39-R003: the queue stores a check encrypted, so its save can fail after a wait (no key). The drawer waits for it.
test("a check the queue could not store encrypted keeps input and recovery, says so, and asked for the key on open", async () => {
  enqueue.mockRejectedValue(new Error("This daily check was not saved. Keep the form open and try again."));
  const saved = jest.fn();
  const { prepareDailyCheckKey } = require("../lib/writeQueue");
  render(<DailyCheckDrawer horseId="horse" mode="new" initialType="general" onClose={jest.fn()} onSaved={saved} />);
  expect(prepareDailyCheckKey).toHaveBeenCalledWith("horse");
  await userEvent.type(screen.getByTestId("daily-check-drawer-notes"), "Left hind warm");
  await userEvent.click(screen.getByRole("button", { name: "Record Check" }));
  await screen.findByText("This daily check was not saved. Keep the form open and try again.");
  expect(screen.getByTestId("daily-check-drawer-notes")).toHaveValue("Left hind warm");
  expect(recovery.complete).not.toHaveBeenCalled(); expect(saved).not.toHaveBeenCalled();
});
test("an amendment names its horse and check to the queue", async () => {
  enqueue.mockResolvedValue("amend-id"); const saved = jest.fn();
  render(<DailyCheckDrawer horseId="horse" mode="amend" check={{ id: "check-7", check_type: "general", status: "ok",
    amended_at: "2026-12-27T06:00:00Z" }} onClose={jest.fn()} onSaved={saved} />);
  await userEvent.click(screen.getByRole("button", { name: "Save Amendment" }));
  await waitFor(() => expect(saved).toHaveBeenCalledTimes(1));
  expect(enqueue).toHaveBeenCalledWith("daily_check_amend", expect.objectContaining({ method: "patch",
    path: "/horse-ledger/horse/daily-checks/check-7", meta: expect.objectContaining({ horse_id: "horse", check_id: "check-7" }) }));
});
test("a known care queue acknowledgment clears private recovery and closes once", async () => {
  enqueue.mockReturnValue("durable-submission-id"); const saved = jest.fn();
  render(<DailyCheckDrawer horseId="horse" mode="new" initialType="general" onClose={jest.fn()} onSaved={saved} />);
  await userEvent.type(screen.getByTestId("daily-check-drawer-notes"), "Water checked");
  await userEvent.click(screen.getByRole("button", { name: "Record Check" }));
  await waitFor(() => expect(saved).toHaveBeenCalledTimes(1));
  expect(recovery.complete).toHaveBeenCalledTimes(1);
  expect(enqueue).toHaveBeenCalledWith("daily_check", expect.objectContaining({ body: expect.objectContaining({ client_write_id: expect.any(String), notes: "Water checked" }) }));
});
test("unknown owner-request send stays visible and a second click never repeats it", async () => {
  api.post.mockRejectedValue(new Error("Connection lost after send")); const saved = jest.fn();
  render(<OwnerRequestDrawer horseId="horse" onClose={jest.fn()} onSaved={saved} />);
  await userEvent.type(screen.getByTestId("owner-request-drawer-message"), "Please check her blanket");
  await userEvent.click(screen.getByTestId("owner-request-submit"));
  await screen.findAllByText(/request outcome needs confirmation/i);
  await userEvent.click(screen.getByTestId("owner-request-submit"));
  expect(api.post).toHaveBeenCalledTimes(1); expect(saved).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
  expect(screen.getByTestId("owner-request-drawer-message")).toHaveValue("Please check her blanket");
  await userEvent.click(screen.getByTestId("owner-request-drawer-close"));
  expect(recovery.guardLeave).toHaveBeenCalledTimes(1);
});

test("a failed encrypted preservation prevents both care and owner-request mutations", async () => {
  recovery.preserve.mockRejectedValue(new Error("Private storage unavailable"));
  const first = render(<DailyCheckDrawer horseId="horse" mode="new" initialType="general" onClose={jest.fn()} onSaved={jest.fn()} />);
  await userEvent.type(screen.getByTestId("daily-check-drawer-notes"), "Keep me");
  await userEvent.click(screen.getByRole("button", { name: "Record Check" }));
  await screen.findByText("Private storage unavailable");
  expect(enqueue).not.toHaveBeenCalled(); first.unmount();
  render(<OwnerRequestDrawer horseId="horse" onClose={jest.fn()} onSaved={jest.fn()} />);
  await userEvent.type(screen.getByTestId("owner-request-drawer-message"), "Keep my request");
  await userEvent.click(screen.getByTestId("owner-request-submit"));
  await screen.findByText("Private storage unavailable");
  expect(api.post).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
});
test("a care retry retains the exact command and timestamp after a failed queue handoff", async () => {
  enqueue.mockImplementationOnce(() => { throw new Error("Storage full"); }).mockReturnValue("durable");
  render(<DailyCheckDrawer horseId="horse" mode="new" initialType="general" onClose={jest.fn()} onSaved={jest.fn()} />);
  await userEvent.type(screen.getByTestId("daily-check-drawer-notes"), "Water checked");
  await userEvent.click(screen.getByRole("button", { name: "Record Check" }));
  await screen.findByText("Storage full");
  const original = enqueue.mock.calls[0];
  await userEvent.click(screen.getByRole("button", { name: "Record Check" }));
  await waitFor(() => expect(enqueue).toHaveBeenCalledTimes(2));
  expect(enqueue.mock.calls[1]).toEqual(original);
  expect(recovery.preserve.mock.calls[1][0].submission.body.checked_at).toEqual(original[1].body.checked_at);
});

test("a recorded owner request is recovered by receipt without a second send", async () => {
  api.post.mockRejectedValue(new Error("Lost response"));
  api.get.mockResolvedValue({ data: { state: "complete", request: { id: "request-1" }, notification: { status: "not_emitted" } } });
  const saved = jest.fn(); render(<OwnerRequestDrawer horseId="horse" onClose={jest.fn()} onSaved={saved} />);
  await userEvent.type(screen.getByTestId("owner-request-drawer-message"), "Please check turnout gear");
  await userEvent.click(screen.getByTestId("owner-request-submit"));
  await screen.findAllByText(/request outcome needs confirmation/i);
  const command = api.post.mock.calls[0][1];
  await userEvent.click(screen.getByTestId("owner-request-submit"));
  await waitFor(() => expect(saved).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledWith(`/horse-ledger/horse/owner-service-requests/create-receipts/${command.request_id}`, {_expectedUser:"staff",_expectedBarn:"barn"});
  expect(recovery.complete).toHaveBeenCalledTimes(1);
});


test.each(["actor","horse"])("late owner request completion cannot clear another %s context",async(kind)=>{
 let finish;api.post.mockImplementation(()=>new Promise(resolve=>{finish=resolve;}));const saved=jest.fn();
 const view=render(<OwnerRequestDrawer horseId="horse" onClose={jest.fn()} onSaved={saved}/>);
 await userEvent.type(screen.getByTestId("owner-request-drawer-message"),"Original private request");await userEvent.click(screen.getByTestId("owner-request-submit"));
 await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
 expect(api.post.mock.calls[0][2]).toEqual({_expectedUser:"staff",_expectedBarn:"barn"});
 if(kind==="actor")mockActor={id:"another",barn_id:"other",role:"horse_owner"};
 view.rerender(<OwnerRequestDrawer horseId={kind==="horse"?"other-horse":"horse"} onClose={jest.fn()} onSaved={saved}/>);
 await act(async()=>finish({data:{ok:true,id:"recorded",request_created:true}}));
 expect(recovery.complete).not.toHaveBeenCalled();expect(saved).not.toHaveBeenCalled();expect(screen.getByTestId("owner-request-submit")).toBeDisabled();
});
