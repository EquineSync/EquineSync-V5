import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import RoleIntake from "./RoleIntake";
import { api } from "../lib/api";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
const mockPreserve = jest.fn(async () => true);
const mockComplete = jest.fn(async () => true);
let mockOptions;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => {
  mockOptions = options;
  return { status: "ready", ready: true, preserve: mockPreserve, complete: mockComplete };
} }));
const configs = [
  ["staff", "groom", "staff-preferred-name", "staff-intake-save", "/staff-intake/profile"],
  ["manager", "barn_manager", "manager-preferred-name", "manager-intake-save", "/manager-intake/profile"],
  ["trainer", "trainer", "trainer-preferred-name", "trainer-intake-save", "/trainer-intake/profile"],
  ["barn-owner", "barn_owner", "barn-owner-preferred-name", "barn-owner-intake-save", "/barn-owner-intake/profile"],
  ["owner", "horse_owner", "owner-preferred-name", "owner-intake-save", "/owner-intake/profile"],
  ["rider", "rider", "rider-profile-preferred-name", "rider-profile-save", "/rider/profile"],
  ["guardian", "parent", "guardian-minor-display-name", "guardian-intake-save", "/guardian/minor-rider-profile"],
];
const element = (config) => <MemoryRouter><RoleIntake forcedProfile={config[0]} /></MemoryRouter>;
const setup = async (config = configs[0]) => {
  mockUser = { id: "author", barn_id: "barn", role: config[1] };
  const view=render(element(config));await screen.findByTestId(config[2]);
  await waitFor(() => expect(mockOptions.enabled).toBe(true));return view;
};
const restore = (form, pendingSave = null, baseVersion = "new") => act(() => mockOptions.onRestore({ form, pendingSave, baseVersion }));
const fieldFor = (config) => config[0] === "guardian" ? "minor_display_name" : "preferred_name";
beforeEach(() => {
  jest.clearAllMocks();mockOptions=null;mockPreserve.mockResolvedValue(true);mockComplete.mockResolvedValue(true);
  api.get.mockImplementation(async () => ({ data: { recovery_version: "new", completion: { percent: 0 } } }));
});
test.each(configs)("%s preserves raw fields without submitting or approving", async (...config) => {
  await setup(config);restore({[fieldFor(config)]:"Unfinished private input"});
  expect(screen.getByTestId(config[2])).toHaveValue("Unfinished private input");expect(api.post).not.toHaveBeenCalled();
  expect(mockOptions.subjectId).toBe("author");expect(mockOptions.sourceVersion).toBe("role-profile:v1");
  expect(mockOptions.value.form).not.toHaveProperty("consent_status");expect(mockOptions.value.form).not.toHaveProperty("recovery_version");
  act(()=>mockOptions.onLock());expect(screen.getByTestId(config[2])).toHaveValue("");expect(screen.getByTestId(config[2])).toBeDisabled();
});
test.each(configs)("%s uses its exact explicit command and receipt", async (...config) => {
  await setup(config);const field=fieldFor(config);restore({[field]:"Private edit"});
  api.post.mockResolvedValue({data:{status:"saved",profile:{[field]:"Private edit",recovery_version:"saved-version",completion:{percent:10}}}});
  fireEvent.click(screen.getByTestId(config[3]));await waitFor(()=>expect(mockComplete).toHaveBeenCalledTimes(1));
  const [endpoint,command]=api.post.mock.calls[0];expect(endpoint).toBe(config[4]+"/save-commands");
  expect(command.profile[field]).toBe("Private edit");expect(command.profile).not.toHaveProperty("consent_status");
  expect(command.base_version).toBe("new");expect(api.post.mock.calls[0][2]).toEqual({_expectedUser:"author",_expectedBarn:"barn"});expect(mockPreserve.mock.calls[0][0].pendingSave.request_id).toBe(command.request_id);
});
test("storage failure retains input and sends no command",async()=>{
  await setup();restore({preferred_name:"Keep this"});mockPreserve.mockRejectedValue(new Error("Private storage unavailable"));
  fireEvent.click(screen.getByTestId(configs[0][3]));await screen.findByText("Private storage unavailable");
  expect(api.post).not.toHaveBeenCalled();expect(screen.getByTestId(configs[0][2])).toHaveValue("Keep this");
});
test("lost reply and restored pending save use only receipt GET; missing receipt remains held",async()=>{
  await setup();restore({preferred_name:"Keep this"});api.post.mockRejectedValue(new Error("Lost reply"));
  fireEvent.click(screen.getByTestId(configs[0][3]));await screen.findByText("Lost reply");
  expect(screen.getByTestId(configs[0][2])).toBeDisabled();const pending=mockOptions.value.pendingSave;restore({preferred_name:"Keep this"},pending);
  api.get.mockRejectedValue({response:{status:404,data:{detail:{message:"Receipt not available"}}}});
  fireEvent.click(screen.getByText("Check profile save"));await screen.findByText("Receipt not available");expect(mockOptions.value.pendingSave).toEqual(pending);
  api.get.mockResolvedValue({data:{status:"saved",profile:{preferred_name:"Saved version",recovery_version:"saved",completion:{percent:10}}}});
  fireEvent.click(screen.getByText("Check profile save"));await waitFor(()=>expect(mockComplete).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);expect(api.get).toHaveBeenLastCalledWith(`/staff-intake/profile/save-receipts/${pending.request_id}`, {_expectedUser:"author",_expectedBarn:"barn"});
  expect(screen.getByTestId(configs[0][2])).toHaveValue("Saved version");
});
test("stale source requires current-profile review and explicit rebase without automatic save",async()=>{
  await setup();restore({preferred_name:"My edits"},null,"older");
  api.post.mockRejectedValue({response:{status:409,data:{detail:{code:"profile_source_changed",message:"This profile changed"}}}});
  fireEvent.click(screen.getByTestId(configs[0][3]));await screen.findByText("This profile changed");expect(screen.getByTestId(configs[0][2])).toHaveValue("My edits");
  api.get.mockResolvedValue({data:{preferred_name:"Later saved name",recovery_version:"later",completion:{percent:10}}});
  fireEvent.click(screen.getByText("Review current saved profile"));await screen.findByText("Later saved name");expect(mockOptions.value.baseVersion).toBe("older");
  fireEvent.click(screen.getByText("Keep my edits against this version"));await waitFor(()=>expect(mockOptions.value.baseVersion).toBe("later"));
  expect(screen.getByTestId(configs[0][2])).toHaveValue("My edits");expect(api.post).toHaveBeenCalledTimes(1);
});
test.each(["lock","account","barn","role"])("late response after %s change cannot complete or repopulate editor",async(kind)=>{
  const view=await setup();restore({preferred_name:"Old account input"});let resolve;api.post.mockReturnValue(new Promise(done=>{resolve=done;}));
  fireEvent.click(screen.getByTestId(configs[0][3]));await waitFor(()=>expect(api.post).toHaveBeenCalled());
  if(kind==="lock")act(()=>mockOptions.onLock());else{mockUser={...mockUser,...(kind==="account"?{id:"other"}:kind==="barn"?{barn_id:"other"}:{role:"working_student"})};view.rerender(element(configs[0]));}
  await act(async()=>resolve({data:{status:"saved",profile:{preferred_name:"Old response",recovery_version:"old"}}}));
  expect(screen.getByTestId(configs[0][2])).toHaveValue("");expect(mockComplete).not.toHaveBeenCalled();
});
test("late initial load after lock cannot restore plaintext",async()=>{
  let resolve;api.get.mockImplementation(path=>path==="/staff-intake/profile"?new Promise(done=>{resolve=done;}):Promise.resolve({data:{}}));
  mockUser={id:"author",barn_id:"barn",role:"groom"};render(element(configs[0]));act(()=>mockOptions.onLock());
  await act(async()=>resolve({data:{preferred_name:"Private delayed response",recovery_version:"old"}}));
  expect(screen.queryByDisplayValue("Private delayed response")).not.toBeInTheDocument();
});
test("known rejection with failed journal clear remains editable without unhandled rejection",async()=>{
  await setup();restore({preferred_name:"Correct this"});
  mockPreserve.mockResolvedValueOnce(true).mockRejectedValueOnce(new Error("Private update failed"));
  api.post.mockRejectedValue({response:{status:422,data:{detail:"Invalid profile"}}});
  fireEvent.click(screen.getByTestId(configs[0][3]));await screen.findByText("Private update failed");
  expect(screen.getByTestId(configs[0][2])).toBeEnabled();expect(api.post).toHaveBeenCalledTimes(1);
});
test("discard restores the current saved baseline and its source version",async()=>{
  api.get.mockResolvedValue({data:{preferred_name:"Current baseline",recovery_version:"current",completion:{percent:10}}});
  await setup();restore({preferred_name:"Older private edits"},null,"older");act(()=>mockOptions.onDiscard());
  expect(screen.getByTestId(configs[0][2])).toHaveValue("Current baseline");expect(mockOptions.value.baseVersion).toBe("current");
});

test("preservation await cannot inherit a replacement dispatch identity",async()=>{
  await setup();restore({preferred_name:"Original author input"});
  let resolve;mockPreserve.mockReturnValueOnce(new Promise(done=>{resolve=done;}));
  fireEvent.click(screen.getByTestId(configs[0][3]));
  mockUser={id:"replacement",barn_id:"new-barn",role:"groom"};
  api.post.mockRejectedValue(new Error("This saved work belongs to another session."));
  await act(async()=>resolve(true));
  expect(api.post.mock.calls[0][2]).toEqual({_expectedUser:"author",_expectedBarn:"barn"});
  expect(mockComplete).not.toHaveBeenCalled();
});
