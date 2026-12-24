// FD-2026-10-05-49: moving a horse to a new barn or a new trainer.

const mockTransitionExecute=jest.fn();
jest.mock("../hooks/useCareEditor",()=>({__esModule:true,default:options=>{const [busy,setBusy]=require("react").useState(false);return {busy,read:require("../lib/api").api.get,disabled:false,locked:false,pending:false,recovery:{status:"inactive"},guardLeave:fn=>fn(),execute:async(action,data)=>{setBusy(true);try{const result=await mockTransitionExecute(action,data);if(result)await options.onSuccess?.(result.data,action);return result;}finally{setBusy(false);}}};}}));
jest.mock("../hooks/useCareRead",()=>({__esModule:true,default:()=>require("../lib/api").api.get}));
beforeEach(()=>{mockTransitionExecute.mockReset();mockTransitionExecute.mockResolvedValue({data:{ok:true}});});
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import HorseMoves, { OWNER_OUTCOME } from "./HorseMoves";

const horses = [{ id: "h1", name: "Bella" }];
const wire = (moves = [], extra = {}) => api.get.mockImplementation((url) => Promise.resolve({ data:
  url === "/horse-moves" ? moves : url === "/horses" ? horses
  : url === "/horse-moves/barns" ? [{ id: "b2", name: "Birch Stables" }]
  : url === "/horse-moves/trainers" ? [{ id: "t1", full_name: "Avery", current: true }, { id: "t2", full_name: "Blake", current: false }]
  : extra[url] || [] }));

beforeEach(() => { api.post.mockReset(); api.post.mockResolvedValue({ data: {} }); api.get.mockReset(); });

test("a move to a new barn: pick the horse, find the barn, start", async () => {
  wire();
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  await screen.findByRole("option", { name: "Bella" });
  await userEvent.selectOptions(screen.getByTestId("horse-moves-horse"), "h1");
  expect(screen.getByTestId("horse-moves-submit")).toBeDisabled();
  await userEvent.type(screen.getByTestId("horse-moves-query"), "birch");
  await userEvent.click(screen.getByTestId("horse-moves-search"));
  await userEvent.click(await screen.findByRole("radio"));
  await userEvent.click(screen.getByTestId("horse-moves-submit"));
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("facility", { horse_id: "h1", destination_barn_id: "b2", note: null }));
});

test("a move to a new trainer offers every trainer but the current one", async () => {
  wire();
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  await screen.findByRole("option", { name: "Bella" });
  await userEvent.selectOptions(screen.getByTestId("horse-moves-kind"), "trainer");
  await userEvent.selectOptions(screen.getByTestId("horse-moves-horse"), "h1");
  await screen.findByRole("option", { name: "Blake" });
  expect(screen.queryByRole("option", { name: "Avery" })).not.toBeInTheDocument();
  await userEvent.selectOptions(screen.getByTestId("horse-moves-trainer"), "t2");
  await userEvent.click(screen.getByTestId("horse-moves-submit"));
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("trainer", { horse_id: "h1", new_trainer_user_id: "t2", note: null }));
});

test("a move waiting on me is shown first; a completed one says what happened to the owner's account", async () => {
  wire([
    { id: "m1", kind: "facility", status: "awaiting_destination", horse_name: "Bella", destination_barn_name: "Birch Stables", initiated_by_name: "Olive", created_at: "2026-10-05T10:00:00Z", can_answer: true },
    { id: "m2", kind: "facility", status: "completed", horse_name: "Duke", destination_barn_name: "Birch Stables", initiated_by_name: "Olive", created_at: "2026-10-04T10:00:00Z", owner_account_outcome: "stays_other_horses", can_delete_retained: true },
  ]);
  jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  expect(await screen.findByTestId("horse-moves-waiting")).toHaveTextContent("Bella");
  expect(screen.getByTestId("horse-move-owner-m2")).toHaveTextContent("added to the new barn as well");
  await userEvent.click(screen.getByTestId("horse-move-approve-m1"));
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("approve", {confirmed:true}));
  await userEvent.click(screen.getByTestId("horse-move-delete-m2"));
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("delete-retained", {confirmed:true}));
});

test("a removal a hold kept part of says so in one neutral sentence and stays open", async () => {
  // core/horse_moves.delete_retained: the barn sees one total kept back, never a hold (the lead on #1672, 8023155691).
  wire([
    { id: "m5", kind: "facility", status: "completed", horse_name: "Duke", destination_barn_name: "Birch Stables", initiated_by_name: "Olive", created_at: "2026-10-04T10:00:00Z", retained_kept_back: 2, can_delete_retained: true },
    { id: "m6", kind: "facility", status: "completed", horse_name: "Comet", destination_barn_name: "Birch Stables", initiated_by_name: "Olive", created_at: "2026-10-03T10:00:00Z", retained_kept_back: 0, retained_deleted_at: "2026-10-06T10:00:00Z" },
  ]);
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  expect(await screen.findByTestId("horse-move-kept-back-m5")).toHaveTextContent("Some records must be kept for now and were not deleted.");
  expect(screen.getByTestId("horse-move-delete-m5")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-move-kept-back-m6")).toBeNull();
});

test("removing what the old barn kept says the health records are archived, not deleted", async () => {
  // The clinical archive (the lead on #1672, 8028475205 and 8033271976): kept for at least seven years, out of the barn's sight.
  wire([
    { id: "m7", kind: "facility", status: "completed", horse_name: "Duke", destination_barn_name: "Birch Stables", initiated_by_name: "Olive", created_at: "2026-10-04T10:00:00Z", can_delete_retained: true },
    { id: "m8", kind: "facility", status: "completed", horse_name: "Comet", destination_barn_name: "Birch Stables", initiated_by_name: "Olive", created_at: "2026-10-03T10:00:00Z", retained_deleted_at: "2026-10-06T10:00:00Z" },
  ]);
  const confirm = jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  const button = await screen.findByTestId("horse-move-delete-m7");
  expect(button).toHaveTextContent("Remove the Records We Kept");
  await userEvent.click(button);
  expect(confirm).toHaveBeenCalledWith("Remove what you kept about Duke? Its vet, farrier, injury, medication and wellness records are kept for at least seven years, and your barn won't see them. A vet or farrier visit shared with another horse whose records you still keep stays, for that horse. Its daily checks, alerts and feed tasks are deleted. This can't be undone.");
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("delete-retained", {confirmed:true}));
  expect(screen.getByTestId("horse-move-retained-m8")).toHaveTextContent("The old barn removed what it kept on");
  expect(screen.getByTestId("horse-move-retained-m8")).toHaveTextContent("Its health records are kept for at least seven years, out of the barn's sight.");
  confirm.mockRestore();
});

test("every owner outcome the server sends has words, including an owner who works at the old barn", async () => {
  // core/horse_moves.py _settle_owner and the no-account case
  for (const key of ["moved_with_horse", "stays_other_horses", "stays_staff", "stays_other_role", "already_at_destination", "account_elsewhere", "no_account"]) {
    expect(OWNER_OUTCOME[key]).toEqual(expect.any(String));
  }
  wire([{ id: "m4", kind: "facility", status: "completed", horse_name: "Duke", destination_barn_name: "Birch Stables", initiated_by_name: "Tess", created_at: "2026-10-04T10:00:00Z", owner_account_outcome: "stays_staff" }]);
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  expect(await screen.findByTestId("horse-move-owner-m4")).toHaveTextContent("works at the old barn");
});

test("a trainer who no longer has the horse can delete their own training records", async () => {
  wire([{ id: "m3", kind: "trainer", status: "completed", horse_name: "Bella", to_trainer_name: "Blake", from_trainer_name: "Avery", initiated_by_name: "Morgan", created_at: "2026-10-05T10:00:00Z", can_delete_own_training: true }]);
  jest.spyOn(window, "confirm").mockReturnValue(true);
  render(<MemoryRouter><HorseMoves /></MemoryRouter>);
  await userEvent.click(await screen.findByTestId("horse-move-delete-training-m3"));
  await waitFor(() => expect(mockTransitionExecute).toHaveBeenCalledWith("delete-my-training", {confirmed:true}));
  expect(screen.queryByTestId("horse-move-delete-m3")).not.toBeInTheDocument();
});



test("move authoring stays frozen while the submitted command is outstanding",async()=>{
 wire();let finish;mockTransitionExecute.mockImplementation(()=>new Promise(resolve=>{finish=resolve;}));
 render(<MemoryRouter><HorseMoves /></MemoryRouter>);await screen.findByRole("option",{name:"Bella"});
 await userEvent.selectOptions(screen.getByTestId("horse-moves-horse"),"h1");await userEvent.type(screen.getByTestId("horse-moves-query"),"birch");await userEvent.click(screen.getByTestId("horse-moves-search"));await userEvent.click(await screen.findByRole("radio"));
 await userEvent.type(screen.getByTestId("horse-moves-note"),"Original note");await userEvent.click(screen.getByTestId("horse-moves-submit"));
 expect(screen.getByTestId("horse-moves-note")).toBeDisabled();expect(screen.getByTestId("horse-moves-horse")).toBeDisabled();await userEvent.type(screen.getByTestId("horse-moves-note"),"changed");expect(screen.getByTestId("horse-moves-note")).toHaveValue("Original note");
 await act(async()=>finish({data:{id:"move"}}));
});

test("an old destination search cannot replace a newer query result",async()=>{
 const answers={};api.get.mockImplementation((url,config)=>url==="/horse-moves/barns"?new Promise(resolve=>{answers[config.params.q]=resolve;}):Promise.resolve({data:url==="/horses"?horses:[]}));
 render(<MemoryRouter><HorseMoves /></MemoryRouter>);const query=screen.getByTestId("horse-moves-query");await userEvent.type(query,"old");await userEvent.click(screen.getByTestId("horse-moves-search"));
 await userEvent.clear(query);await userEvent.type(query,"new");await userEvent.click(screen.getByTestId("horse-moves-search"));
 await act(async()=>answers.new({data:[{id:"new",name:"New result"}]}));await act(async()=>answers.old({data:[{id:"old",name:"Old result"}]}));
 expect(screen.getByTestId("horse-moves-barn-new")).toBeInTheDocument();expect(screen.queryByTestId("horse-moves-barn-old")).not.toBeInTheDocument();
});
