import React, { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import useCareEditor from "./useCareEditor";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";
let mockUser = { id: "manager", role: "barn_manager", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
let options, preserved, mountedEditor;
function Harness({ subject = "horse", name = "profile", record = "feeding" }) {
  const [form, setForm] = useState({ amount_value: "" });
  const editor = useCareEditor({ name, subjectId: subject, recordId: record, form, setForm, label: "Care" });
  mountedEditor = editor;
  return <><input aria-label="raw amount" value={form.amount_value || ""} onChange={e => setForm({ amount_value: e.target.value })} />
    <p>{editor.error || editor.sourceError}</p><p>{editor.pending ? "pending" : "clear"}</p><p>{editor.locked ? "locked" : "open"}</p>
    <button disabled={editor.disabled} onClick={() => editor.execute("save", { feeding: form })}>Save</button>
    <button onClick={editor.check}>Check</button><button onClick={editor.refreshSource}>Review source</button></>;
}
beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  mockUser = { id: "manager", role: "barn_manager", barn_id: "barn" }; api.get.mockReset(); api.post.mockReset();
  preserved = jest.fn().mockResolvedValue(true);
  useProtectedDraft.mockImplementation(value => { options = value; return { ready: true, preserve: preserved, complete: jest.fn().mockResolvedValue(true), guardLeave: action => action() }; });
  api.get.mockResolvedValue({ data: { source_version: "source-1" } });
  api.post.mockImplementation((path, body) => Promise.resolve({ data: { state: "completed", adapter: "care_editor_profile", action: "save", request_id: body.request_id, result: { ok: true } } }));
});
test("raw invalid numeric input is preserved before the exact subject command", async () => {
  render(<Harness />); await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "1.." } });
  expect(options.value.form.amount_value).toBe("1..");
  fireEvent.click(screen.getByText("Save")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(preserved.mock.calls[0][0]).toEqual(expect.objectContaining({ form: { amount_value: "1.." }, baseVersion: "source-1", pendingCreate: expect.objectContaining({ action: "save", state: "unknown" }) }));
  expect(api.post.mock.calls[0][1].context).toEqual({ subject_id: "horse", record_id: "feeding", source_version: "everyday-editor:v1" });
});
test("restore retains the old source until the user explicitly reviews it", async () => {
  render(<Harness />); await waitFor(() => expect(api.get).toHaveBeenCalled());
  act(() => options.onRestore({ form: { amount_value: "-" }, baseVersion: "old-source", pendingCreate: null }));
  expect(screen.getByLabelText("raw amount")).toHaveValue("-");
  fireEvent.click(screen.getByText("Save")); await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].base_version).toBe("old-source");
});
test("an unavailable source blocks submission and preserves raw input", async () => {
  api.get.mockRejectedValue(new Error("offline")); render(<Harness />);
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "2." } });
  await screen.findByText(/current record could not be checked/);
  expect(screen.getByText("Save")).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByLabelText("raw amount")).toHaveValue("2.");
});
test("unknown care outcomes are checked by GET without repeating the mutation", async () => {
  api.post.mockRejectedValue(new Error("Lost response")); render(<Harness />);
  await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled()); fireEvent.click(screen.getByText("Save"));
  await screen.findByText("pending"); const request = api.post.mock.calls[0][1].request_id;
  api.get.mockImplementation(path => Promise.resolve({ data: path.includes("editor-commands") ? { state: "completed", adapter: "care_editor_profile", action: "save", request_id: request, result: { ok: true } } : { source_version: "source-2" } }));
  fireEvent.click(screen.getByText("Check")); await screen.findByText("clear");
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.get).toHaveBeenCalledWith(`/editor-commands/care_editor_profile/save/${request}`, expect.objectContaining({ _expectedUser: "manager", _expectedBarn: "barn" }));
});
test("a horse switch seals this reused editor and late source reads cannot unlock it", async () => {
  let resolve; api.get.mockReturnValue(new Promise(r => { resolve = r; })); const view = render(<Harness />);
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "3." } });
  view.rerender(<Harness subject="other-horse" />); await act(async () => resolve({ data: { source_version: "stale" } }));
  expect(screen.getByText("locked")).toBeInTheDocument(); expect(screen.getByLabelText("raw amount")).toHaveValue(""); expect(screen.getByText("Save")).toBeDisabled();
});
test("known completion cannot be submitted a second time without editing", async () => {
  render(<Harness />); await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  fireEvent.click(screen.getByText("Save")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled()); fireEvent.click(screen.getByText("Save"));
  await screen.findByText(/already been recorded/); expect(api.post).toHaveBeenCalledTimes(1);
});
test("loading the current source alone does not dirty a blank raw editor", async () => {
  render(<Harness />); await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  expect(options.value.baseVersion).toBe("source-1"); expect(options.dirty).toBe(false);
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "1." } });
  expect(options.dirty).toBe(true);
});
test("restoring access inputs never applies the saved guardian choices", async () => {
  render(<Harness name="access_guardian" subject="student" record={null} />);
  await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  act(() => options.onRestore({ form: { amount_value: "private reason" }, baseVersion: "old-access", pendingCreate: null }));
  expect(screen.getByLabelText("raw amount")).toHaveValue("private reason");
  expect(api.post).not.toHaveBeenCalled();
});

test("a completed action does not suppress a different target with the same raw fields", async () => {
  render(<Harness />); await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  await act(async () => mountedEditor.execute("save", { grant_id: "first" }));
  await act(async () => mountedEditor.execute("save", { grant_id: "second" }));
  expect(api.post).toHaveBeenCalledTimes(2);
});
test("a late record read cannot return across the current actor boundary", async () => {
  render(<Harness />); await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  let resolve; api.get.mockReturnValueOnce(new Promise(r => { resolve = r; }));
  let outcome; const response = mountedEditor.read("/horses/horse").catch(error => { outcome = error.message; });
  mockUser = { id: "other", role: "horse_owner", barn_id: "barn" };
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "1" } });
  await act(async () => { resolve({ data: { private: "old actor data" } }); await response; });
  expect(outcome).toMatch(/context changed/);
});
test("reviewing changed source values keeps the restored baseline until explicit acceptance", async () => {
  render(<Harness />); await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  act(() => options.onRestore({ form: { amount_value: "2." }, baseVersion: "old-source", pendingCreate: null }));
  api.get.mockResolvedValue({ data: { source_version: "new-source", review: [{ label: "Feeding", values: { amount_value: 3 } }] } });
  await act(async () => mountedEditor.reviewSource());
  expect(options.value.baseVersion).toBe("old-source");
  expect(options.value.form.amount_value).toBe("2.");
  expect(mountedEditor.sourceReview.review[0].values.amount_value).toBe(3);
  act(() => mountedEditor.acceptReviewedSource());
  expect(options.value.baseVersion).toBe("new-source"); expect(api.post).not.toHaveBeenCalled();
});

test("a retained acknowledged action remains protected after reload while changed input is allowed",async()=>{
 const view=render(<Harness />);await waitFor(()=>expect(screen.getByText("Save")).not.toBeDisabled());
 fireEvent.change(screen.getByLabelText("raw amount"),{target:{value:"4."}});fireEvent.click(screen.getByText("Save"));
 await waitFor(()=>expect(options.value.acknowledged?.input_hash).toMatch(/^[a-f0-9]{64}$/));
 const saved=JSON.parse(JSON.stringify(options.value));view.unmount();render(<Harness />);act(()=>options.onRestore(saved));
 await waitFor(()=>expect(screen.getByText("Save")).not.toBeDisabled());fireEvent.click(screen.getByText("Save"));await screen.findByText(/already been recorded/);expect(api.post).toHaveBeenCalledTimes(1);
 fireEvent.change(screen.getByLabelText("raw amount"),{target:{value:"5."}});fireEvent.click(screen.getByText("Save"));await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
});

test("checking a restored pending action persists its exact fingerprint without repeating its write",async()=>{
 api.post.mockRejectedValue(new Error("lost acknowledgement"));const view=render(<Harness />);await waitFor(()=>expect(screen.getByText("Save")).not.toBeDisabled());
 fireEvent.change(screen.getByLabelText("raw amount"),{target:{value:"6."}});fireEvent.click(screen.getByText("Save"));await screen.findByText("pending");
 const saved=JSON.parse(JSON.stringify(preserved.mock.calls[0][0]));expect(saved.submittedAction.data_hash).toMatch(/^[a-f0-9]{64}$/);view.unmount();
 api.get.mockImplementation(path=>Promise.resolve({data:path.includes("editor-commands")?{adapter:"care_editor_profile",action:"save",request_id:saved.pendingCreate.request_id,state:"completed",result:{ok:true}}:{source_version:"source-2"}}));
 render(<Harness />);act(()=>options.onRestore(saved));fireEvent.click(screen.getByText("Check"));await screen.findByText("clear");
 expect(options.value.acknowledged).toEqual(saved.submittedAction);fireEvent.click(screen.getByText("Save"));await screen.findByText(/already been recorded/);expect(api.post).toHaveBeenCalledTimes(1);
});

function AccessNoticeHarness({name="access_report"}) {
  const [form,setForm]=useState({details:""});
  const editor=useCareEditor({name,subjectId:"barn",recordId:null,form,setForm,label:"Protected report"});
  mountedEditor=editor;
  const CareEditorStatus=require("../components/CareEditorStatus").default;
  return <><CareEditorStatus editor={editor}/><p>{editor.locked?"sealed":"current"}</p><p>{editor.pending?"held":"resolved"}</p></>;
}
function restoreAccessNotice() {
  act(()=>options.onRestore({form:{details:"private unsent concern"},baseVersion:"old-report-source",pendingCreate:{request_id:"saved-access-notices",action:"create",state:"unknown"}}));
}
test("only explicit repair completes the original saved inbox batch and then reads its receipt",async()=>{
  api.get.mockImplementation(path=>Promise.resolve({data:path.endsWith("/local-notices")?{available:true,count:2}:path.includes("editor-commands")?{adapter:"care_editor_access_report",action:"create",request_id:"saved-access-notices",state:"completed",result:{id:"report",status:"open"}}:{source_version:"current-report"}}));
  api.post.mockResolvedValue({data:{ok:true}});
  render(<AccessNoticeHarness/>);restoreAccessNotice();
  const button=await screen.findByRole("button",{name:"Complete saved inbox notices"});
  expect(api.post).not.toHaveBeenCalled();expect(screen.getByText(/does not repeat the access change/)).toBeInTheDocument();
  fireEvent.click(button);fireEvent.click(button);await screen.findByText("resolved");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/editor-commands/care_editor_access_report/create/saved-access-notices/local-notices",{},expect.objectContaining({_expectedUser:"manager",_expectedBarn:"barn"}));
  expect(api.get).toHaveBeenCalledWith("/editor-commands/care_editor_access_report/create/saved-access-notices",expect.objectContaining({_expectedUser:"manager",_expectedBarn:"barn"}));
});
test("a cancelled transfer's saved notices can be completed too: the other owners are still to be told",async()=>{
  api.get.mockImplementation(path=>Promise.resolve({data:path.endsWith("/local-notices")?{available:true,count:1}:{}}));
  render(<AccessNoticeHarness name="access_ledger"/>);
  act(()=>options.onRestore({form:{details:"private unsent concern"},baseVersion:"old-report-source",pendingCreate:{request_id:"saved-cancel-notices",action:"cancel_removal",state:"unknown"}}));
  expect(await screen.findByRole("button",{name:"Complete saved inbox notices"})).toBeInTheDocument();
});
test("a late saved-notice eligibility response cannot expose a repair button for another actor",async()=>{
  let resolve;
  api.get.mockImplementation(path=>path.endsWith("/local-notices")?new Promise(r=>{resolve=r;}):Promise.resolve({data:{source_version:"current-report"}}));
  const view=render(<AccessNoticeHarness/>);restoreAccessNotice();await waitFor(()=>expect(resolve).toBeDefined());
  mockUser={id:"different",role:"barn_manager",barn_id:"barn"};view.rerender(<AccessNoticeHarness/>);
  await act(async()=>resolve({data:{available:true,count:2}}));
  expect(screen.queryByRole("button",{name:"Complete saved inbox notices"})).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});
test("a late saved-notice repair cannot consume the old receipt in another actor context",async()=>{
  let resolve;
  api.get.mockImplementation(path=>Promise.resolve({data:path.endsWith("/local-notices")?{available:true,count:2}:{source_version:"current-report"}}));
  api.post.mockImplementation(()=>new Promise(r=>{resolve=r;}));
  const view=render(<AccessNoticeHarness/>);restoreAccessNotice();
  fireEvent.click(await screen.findByRole("button",{name:"Complete saved inbox notices"}));await waitFor(()=>expect(resolve).toBeDefined());
  mockUser={id:"different",role:"barn_manager",barn_id:"barn"};view.rerender(<AccessNoticeHarness/>);
  await act(async()=>resolve({data:{ok:true}}));
  expect(api.get.mock.calls.some(([path])=>path.endsWith("/saved-access-notices"))).toBe(false);
  expect(screen.getByText("sealed")).toBeInTheDocument();
});


// FF-04-R004 PR 2 (DelegationCard): reviewSource takes an optional { acceptIf } for a review a caller asks for after its
// own change. Opened from the status panel's button, it is called with the click event, which is never such an option:
// that review always opens for the person and is never accepted for them, whatever the form holds.
test("a review opened by a click opens and is never accepted for the person", async () => {
  render(<Harness />); await waitFor(() => expect(mountedEditor.sourceReview).toBe(null));
  api.get.mockResolvedValue({ data: { source_version: "source-2", review: [] } });
  await act(async () => { await mountedEditor.reviewSource({ type: "click", acceptIf: undefined, target: {} }); });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-2", review: [] });
});

test("a review asked for with acceptIf becomes the baseline only while acceptIf holds, the baseline is unchanged and no review is open", async () => {
  render(<Harness />); await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  api.get.mockResolvedValue({ data: { source_version: "source-2", review: [] } });
  await act(async () => { await mountedEditor.reviewSource({ acceptIf: () => false }); });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-2", review: [] });      // kept for the person
  api.get.mockResolvedValue({ data: { source_version: "source-3", review: [] } });
  await act(async () => { await mountedEditor.reviewSource({ acceptIf: () => true }); });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-3", review: [] });      // a review was open: not accepted
  act(() => mountedEditor.acceptReviewedSource());
  api.get.mockResolvedValue({ data: { source_version: "source-4", review: [] } });
  await act(async () => { await mountedEditor.reviewSource({ acceptIf: () => true }); });
  expect(mountedEditor.sourceReview).toBe(null);                                              // accepted quietly
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "2" } });
  fireEvent.click(screen.getByText("Save")); await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].base_version).toBe("source-4");
});

// The acting lead's review of a7cc2c26 (6 Dec): a review the person asks for is open from the moment they ask, and an
// older review response never replaces a newer one, whichever order the responses arrive in.
test("a review the person asks for counts as open from the moment they ask, and an older response never replaces a newer one", async () => {
  const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };
  render(<Harness />); await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  const own = deferred(); const after = deferred();
  api.get.mockReturnValueOnce(own.promise).mockReturnValueOnce(after.promise);
  let asked; let answered;
  act(() => { asked = mountedEditor.reviewSource(); });                               // the person's review, loading
  act(() => { answered = mountedEditor.reviewSource({ acceptIf: () => true }); });   // a caller's review, asked later
  await act(async () => { after.resolve({ data: { source_version: "source-new", review: [] } }); await answered; });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-new", review: [] });   // not accepted for them
  await act(async () => { own.resolve({ data: { source_version: "source-old", review: [] } }); await asked; });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-new", review: [] });   // the older response is dropped
  act(() => mountedEditor.acceptReviewedSource());
  api.get.mockResolvedValue({ data: { source_version: "source-new" } });
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "3" } });
  fireEvent.click(screen.getByText("Save")); await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].base_version).toBe("source-new");
});
