import React, { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import useCareEditor from "./useCareEditor";
import useProtectedDraft from "./useProtectedDraft";
import { REVIEW_REQUIRED } from "./useRegisteredEditor";
import { api } from "../lib/api";
let mockUser = { id: "manager", role: "barn_manager", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
let options, preserved, mountedEditor;
function Harness({ subject = "horse", name = "profile", record = "feeding", retainOnSuccess }) {
  const [form, setForm] = useState({ amount_value: "" });
  const editor = useCareEditor({ name, subjectId: subject, recordId: record, form, setForm, label: "Care", ...(retainOnSuccess ? { retainOnSuccess } : {}) });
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

test("a kept copy's recorded action remains protected after reload while changed input is allowed",async()=>{
 const view=render(<Harness retainOnSuccess={()=>true} />);await waitFor(()=>expect(screen.getByText("Save")).not.toBeDisabled());
 fireEvent.change(screen.getByLabelText("raw amount"),{target:{value:"4."}});fireEvent.click(screen.getByText("Save"));
 await waitFor(()=>expect(options.value.acknowledged?.input_hash).toMatch(/^[a-f0-9]{64}$/));
 const saved=JSON.parse(JSON.stringify(options.value));view.unmount();render(<Harness retainOnSuccess={()=>true} />);act(()=>options.onRestore(saved));
 await waitFor(()=>expect(screen.getByText("Save")).not.toBeDisabled());fireEvent.click(screen.getByText("Save"));await screen.findByText(/already been recorded/);expect(api.post).toHaveBeenCalledTimes(1);
 fireEvent.change(screen.getByLabelText("raw amount"),{target:{value:"5."}});fireEvent.click(screen.getByText("Save"));await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
});

test("checking a restored pending action settles it, and the same press again is refused without repeating its write",async()=>{
 api.post.mockRejectedValue(new Error("lost acknowledgement"));const view=render(<Harness />);await waitFor(()=>expect(screen.getByText("Save")).not.toBeDisabled());
 fireEvent.change(screen.getByLabelText("raw amount"),{target:{value:"6."}});fireEvent.click(screen.getByText("Save"));await screen.findByText("pending");
 const saved=JSON.parse(JSON.stringify(preserved.mock.calls[0][0]));expect(saved.submittedAction.data_hash).toMatch(/^[a-f0-9]{64}$/);view.unmount();
 api.get.mockImplementation(path=>Promise.resolve({data:path.includes("editor-commands")?{adapter:"care_editor_profile",action:"save",request_id:saved.pendingCreate.request_id,state:"completed",result:{ok:true}}:{source_version:"source-2"}}));
 render(<Harness />);act(()=>options.onRestore(saved));fireEvent.click(screen.getByText("Check"));await screen.findByText("clear");
 expect(options.value).toEqual(expect.objectContaining({pendingCreate:null,acknowledged:null,submittedAction:null}));fireEvent.click(screen.getByText("Save"));await screen.findByText(/already been recorded/);expect(api.post).toHaveBeenCalledTimes(1);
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
  const button=await screen.findByRole("button",{name:"Complete Saved Inbox Notices"});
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
  expect(await screen.findByRole("button",{name:"Complete Saved Inbox Notices"})).toBeInTheDocument();
});
test("a late saved-notice eligibility response cannot expose a repair button for another actor",async()=>{
  let resolve;
  api.get.mockImplementation(path=>path.endsWith("/local-notices")?new Promise(r=>{resolve=r;}):Promise.resolve({data:{source_version:"current-report"}}));
  const view=render(<AccessNoticeHarness/>);restoreAccessNotice();await waitFor(()=>expect(resolve).toBeDefined());
  mockUser={id:"different",role:"barn_manager",barn_id:"barn"};view.rerender(<AccessNoticeHarness/>);
  await act(async()=>resolve({data:{available:true,count:2}}));
  expect(screen.queryByRole("button",{name:"Complete Saved Inbox Notices"})).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});
test("a late saved-notice repair cannot consume the old receipt in another actor context",async()=>{
  let resolve;
  api.get.mockImplementation(path=>Promise.resolve({data:path.endsWith("/local-notices")?{available:true,count:2}:{source_version:"current-report"}}));
  api.post.mockImplementation(()=>new Promise(r=>{resolve=r;}));
  const view=render(<AccessNoticeHarness/>);restoreAccessNotice();
  fireEvent.click(await screen.findByRole("button",{name:"Complete Saved Inbox Notices"}));await waitFor(()=>expect(resolve).toBeDefined());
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

// The focused review of e280e202 (6 Dec): every read of the source is ordered when it is asked for, and each review the
// person asks for is tracked on its own, so no response order or failure can let an older record in or leave the person's
// request stuck. Each case names the order it pins.
const later = () => { let resolve, reject; const promise = new Promise((r, j) => { resolve = r; reject = j; }); return { promise, resolve, reject }; };
const readyHarness = async () => { render(<Harness />); await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled()); };

test("the editor's own refresh after a command drops a review asked before it", async () => {
  await readyHarness();
  const own = later();
  api.get.mockImplementation((path, config) => config?.params?.review ? own.promise : Promise.resolve({ data: { source_version: "source-3" } }));
  let asked; act(() => { asked = mountedEditor.reviewSource(); });
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "7" } });
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(options.value.baseVersion).toBe("source-3"));
  await act(async () => { own.resolve({ data: { source_version: "source-2", review: [{ label: "older", values: {} }] } }); await asked; });
  expect(mountedEditor.sourceReview).toBe(null);
  expect(options.value.baseVersion).toBe("source-3");
});

test("a review of the person's still loading stays theirs after a later one of theirs fails", async () => {
  await readyHarness();
  const one = later(); const two = later(); const answer = later();
  api.get.mockReturnValueOnce(one.promise).mockReturnValueOnce(two.promise).mockReturnValueOnce(answer.promise);
  let a, b, c;
  act(() => { a = mountedEditor.reviewSource(); });
  act(() => { b = mountedEditor.reviewSource(); });
  await act(async () => { two.reject(new Error("timeout")); await b; });
  act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  await act(async () => { answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c; });
  expect(options.value.baseVersion).toBe("source-1");
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });
  await act(async () => { one.resolve({ data: { source_version: "source-older", review: [] } }); await a; });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });
});

test("the quiet path works again once the person has accepted their review", async () => {
  await readyHarness();
  api.get.mockResolvedValueOnce({ data: { source_version: "source-2", review: [] } });
  await act(async () => { await mountedEditor.reviewSource(); });
  act(() => mountedEditor.acceptReviewedSource());
  api.get.mockResolvedValueOnce({ data: { source_version: "source-3", review: [] } });
  await act(async () => { await mountedEditor.reviewSource({ acceptIf: () => true }); });
  expect(options.value.baseVersion).toBe("source-3");
  expect(mountedEditor.sourceReview).toBe(null);
});

test("the quiet path works again once the person's review has failed, even if a caller's failed first", async () => {
  await readyHarness();
  const own = later(); const answer = later();
  api.get.mockReturnValueOnce(own.promise).mockReturnValueOnce(answer.promise);
  let a, c;
  act(() => { a = mountedEditor.reviewSource(); });
  act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  await act(async () => { answer.reject(new Error("offline")); await c; });
  await act(async () => { own.reject(new Error("offline")); await a; });
  api.get.mockResolvedValueOnce({ data: { source_version: "source-5", review: [] } });
  await act(async () => { await mountedEditor.reviewSource({ acceptIf: () => true }); });
  expect(options.value.baseVersion).toBe("source-5");
  expect(mountedEditor.sourceReview).toBe(null);
});

test("an older read that fails after a newer review is on show does not flag it as unreadable", async () => {
  await readyHarness();
  const own = later(); const answer = later();
  api.get.mockReturnValueOnce(own.promise).mockReturnValueOnce(answer.promise);
  let a, c;
  act(() => { a = mountedEditor.reviewSource(); });
  act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  await act(async () => { answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c; });
  await act(async () => { own.reject(new Error("offline")); await a; });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });
  expect(mountedEditor.sourceError).toBe("");
});

test("a restore drops a review the person asked for before it", async () => {
  await readyHarness();
  const own = later();
  api.get.mockReturnValueOnce(own.promise);
  let a; act(() => { a = mountedEditor.reviewSource(); });
  act(() => options.onRestore({ form: { amount_value: "2." }, baseVersion: "old-source", pendingCreate: null }));
  await act(async () => { own.resolve({ data: { source_version: "source-2", review: [] } }); await a; });
  expect(mountedEditor.sourceReview).toBe(null);
});

test("with two reviews of the person's outstanding, accepting the first still keeps the second theirs", async () => {
  await readyHarness();
  const one = later(); const two = later(); const answer = later();
  api.get.mockReturnValueOnce(one.promise).mockReturnValueOnce(two.promise).mockReturnValueOnce(answer.promise);
  let a, b, c;
  act(() => { a = mountedEditor.reviewSource(); });
  act(() => { b = mountedEditor.reviewSource(); });
  await act(async () => { one.resolve({ data: { source_version: "source-2", review: [] } }); await a; });
  act(() => mountedEditor.acceptReviewedSource());
  act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  await act(async () => { answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c; });
  expect(options.value.baseVersion).toBe("source-2");                              // not accepted for them
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });
  await act(async () => { two.resolve({ data: { source_version: "source-two", review: [] } }); await b; });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });   // older than the one on show
});

test("a failed refresh after a command keeps a caller's review asked before the command from becoming the baseline", async () => {
  await readyHarness();
  const answer = later();
  api.get.mockImplementation((path, config) => config?.params?.review ? answer.promise : Promise.reject(new Error("offline")));
  let c; act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "7" } });
  fireEvent.click(screen.getByText("Save"));
  await screen.findByText(/current record could not be checked/);
  await act(async () => { answer.resolve({ data: { source_version: "source-pre-command", review: [] } }); await c; });
  expect(options.value.baseVersion).toBe("source-1");
  expect(mountedEditor.sourceError).not.toBe("");
});

test("of two reviews of the person's answered out of order, the newer stays", async () => {
  await readyHarness();
  const one = later(); const two = later();
  api.get.mockReturnValueOnce(one.promise).mockReturnValueOnce(two.promise);
  let a, b; act(() => { a = mountedEditor.reviewSource(); }); act(() => { b = mountedEditor.reviewSource(); });
  await act(async () => { two.resolve({ data: { source_version: "source-new", review: [] } }); await b; });
  await act(async () => { one.resolve({ data: { source_version: "source-old", review: [] } }); await a; });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-new", review: [] });
});

test("a review the person accepts while a caller's review is outstanding stays their starting version", async () => {
  await readyHarness();
  api.get.mockResolvedValueOnce({ data: { source_version: "source-2", review: [] } });
  await act(async () => { await mountedEditor.reviewSource(); });
  const answer = later(); api.get.mockReturnValueOnce(answer.promise);
  let c; act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  act(() => mountedEditor.acceptReviewedSource());
  await act(async () => { answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c; });
  expect(options.value.baseVersion).toBe("source-2");                                   // their acceptance stands
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });  // the newer record is theirs to review
});

// CodeRabbit on e280e202: the read on mount still loading, whichever answers first, neither hides a caller's later
// review nor replaces it.
test.each([["the read on mount first"], ["the caller's review first"]])("a caller's later review is neither dropped nor replaced by a read on mount still loading (%s)", async (first) => {
  const initial = later(); const answer = later();
  api.get.mockReset(); api.get.mockReturnValueOnce(initial.promise).mockReturnValueOnce(answer.promise);
  render(<Harness />);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  let c; act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  if (first === "the read on mount first") {
    await act(async () => { initial.resolve({ data: { source_version: "source-before" } }); });
    await act(async () => { answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c; });
  } else {
    await act(async () => { answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c; });
    await act(async () => { initial.resolve({ data: { source_version: "source-before" } }); });
  }
  expect(options.value.baseVersion).toBe("source-answer");
  expect(mountedEditor.sourceReview).toBe(null);
});

// A rejected command leaves the baseline marked review-required: the person must look at the record before trying again,
// so a caller's review is never accepted for them over that mark; it opens for them instead.
test("a caller's review is never accepted quietly over a review the editor requires", async () => {
  await readyHarness();
  act(() => options.onRestore({ form: { amount_value: "" }, baseVersion: REVIEW_REQUIRED, pendingCreate: null }));
  expect(options.value.baseVersion).toBe(REVIEW_REQUIRED);
  api.get.mockResolvedValueOnce({ data: { source_version: "source-2", review: [] } });
  await act(async () => { await mountedEditor.reviewSource({ acceptIf: () => true }); });
  expect(options.value.baseVersion).toBe(REVIEW_REQUIRED);
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-2", review: [] });
});

// Focused review of 1bdc3841. Two responses can be handled before React renders again: the person's review then counts
// as on show at once, so a caller's review that lands in the same batch is never accepted over it.
test("a review of the person's and a caller's review answered before a render: nothing is accepted for them", async () => {
  await readyHarness();
  const one = later(); const answer = later();
  api.get.mockReturnValueOnce(one.promise).mockReturnValueOnce(answer.promise);
  let a, c;
  act(() => { a = mountedEditor.reviewSource(); });
  act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  await act(async () => {
    one.resolve({ data: { source_version: "source-mine", review: [] } }); await a;
    answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c;
  });
  expect(options.value.baseVersion).toBe("source-1");
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });
});

// Focused review of 1bdc3841: a review that only opens does not stand in for a baseline, so a refresh asked before it
// still sets the baseline (the newer review stays on show), and still flags the record when it fails.
test("the editor's own refresh after a command still moves the baseline when a review asked after it opens first", async () => {
  await readyHarness();
  const own = later(); const mine = later();
  api.get.mockImplementation((path, config) => config?.params?.review ? mine.promise : own.promise);
  const asked = api.get.mock.calls.length;
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "7" } });
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.get.mock.calls.slice(asked).some(([, c]) => !c?.params?.review)).toBe(true));  // the command's own refresh
  let a; act(() => { a = mountedEditor.reviewSource(); });
  await act(async () => { mine.resolve({ data: { source_version: "source-3", review: [] } }); await a; });
  await act(async () => { own.resolve({ data: { source_version: "source-2" } }); });
  await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  expect(options.value.baseVersion).toBe("source-2");
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-3", review: [] });
});

test("the editor's own refresh after a command that fails still flags the record when a review asked after it opens first", async () => {
  await readyHarness();
  const own = later(); const mine = later();
  api.get.mockImplementation((path, config) => config?.params?.review ? mine.promise : own.promise);
  const asked = api.get.mock.calls.length;
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "7" } });
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.get.mock.calls.slice(asked).some(([, c]) => !c?.params?.review)).toBe(true));  // the command's own refresh
  let a; act(() => { a = mountedEditor.reviewSource({ acceptIf: () => false }); });
  await act(async () => { mine.resolve({ data: { source_version: "source-3", review: [] } }); await a; });
  await act(async () => { own.reject(new Error("offline")); });
  expect(options.value.baseVersion).toBe("source-1");
  expect(mountedEditor.sourceError).toMatch(/could not be checked/);
  expect(screen.getByText("Save")).toBeDisabled();
});

test("a read on mount still sets the first baseline when a caller's review asked after it opens first", async () => {
  const first = later(); const answer = later();
  api.get.mockReset(); api.get.mockReturnValueOnce(first.promise).mockReturnValueOnce(answer.promise);
  render(<Harness />); await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "9" } });
  let c; act(() => { c = mountedEditor.reviewSource({ acceptIf: () => false }); });
  await act(async () => { answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c; });
  await act(async () => { first.resolve({ data: { source_version: "source-first" } }); });
  expect(options.value.baseVersion).toBe("source-first");
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });
  expect(mountedEditor.sourceError).toBe("");
  expect(screen.getByText("Save")).not.toBeDisabled();
});

test("of two caller's reviews, the newer still lands when the older arrives first", async () => {
  await readyHarness();
  const c1 = later(); const c2 = later();
  api.get.mockReturnValueOnce(c1.promise).mockReturnValueOnce(c2.promise);
  let x, y;
  act(() => { x = mountedEditor.reviewSource({ acceptIf: () => true }); });
  act(() => { y = mountedEditor.reviewSource({ acceptIf: () => true }); });
  await act(async () => { c1.resolve({ data: { source_version: "after-answer-1", review: [] } }); await x; });
  await act(async () => { c2.resolve({ data: { source_version: "after-answer-2", review: [] } }); await y; });
  expect(options.value.baseVersion).toBe("after-answer-2");
  expect(mountedEditor.sourceReview).toBe(null);
});

// Focused review of 1bdc3841: a caller's review opens without the person doing anything, so it leaves a failed refresh
// flagged; the person's acceptance of a review sets the baseline and clears it.
test("a caller's review that opens after the refresh failed leaves the record flagged until the person accepts it", async () => {
  await readyHarness();
  const answer = later();
  api.get.mockImplementation((path, config) => config?.params?.review ? answer.promise : Promise.reject(new Error("offline")));
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "7" } });
  fireEvent.click(screen.getByText("Save"));
  await screen.findByText(/current record could not be checked/);
  let c; act(() => { c = mountedEditor.reviewSource({ acceptIf: () => false }); });
  await act(async () => { answer.resolve({ data: { source_version: "source-after", review: [] } }); await c; });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-after", review: [] });
  expect(mountedEditor.sourceError).toMatch(/could not be checked/);
  expect(screen.getByText("Save")).toBeDisabled();
  act(() => mountedEditor.acceptReviewedSource());
  expect(options.value.baseVersion).toBe("source-after");
  expect(mountedEditor.sourceError).toBe("");
});

test("an older read that succeeds after a newer one failed leaves the failure flagged", async () => {
  const first = later(); const mine = later();
  api.get.mockReset(); api.get.mockReturnValueOnce(first.promise).mockReturnValueOnce(mine.promise);
  render(<Harness />); await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  let a; act(() => { a = mountedEditor.reviewSource(); });
  await act(async () => { mine.reject(new Error("offline")); await a; });
  await act(async () => { first.resolve({ data: { source_version: "source-first" } }); });
  expect(options.value.baseVersion).toBe("source-first");
  expect(mountedEditor.sourceError).toMatch(/could not be checked/);
  expect(screen.getByText("Save")).toBeDisabled();
});

test("a review the person accepts is not replaced by an older refresh that lands after", async () => {
  const first = later();
  api.get.mockReset();
  api.get.mockReturnValueOnce(first.promise).mockResolvedValueOnce({ data: { source_version: "source-mine", review: [] } });
  render(<Harness />); await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  await act(async () => { await mountedEditor.reviewSource(); });
  act(() => mountedEditor.acceptReviewedSource());
  await act(async () => { first.resolve({ data: { source_version: "source-first" } }); });
  expect(options.value.baseVersion).toBe("source-mine");
});

// Second focused review (of bce09252). A failed refresh after the person's own command closes a review read before it, so
// a version the command made stale can no longer become the starting version.
test("a review read before the person's own command closes when the refresh after it fails", async () => {
  await readyHarness();
  api.get.mockResolvedValueOnce({ data: { source_version: "source-pre", review: [] } });
  await act(async () => { await mountedEditor.reviewSource(); });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-pre", review: [] });
  api.get.mockRejectedValue(new Error("offline"));
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "7" } });
  fireEvent.click(screen.getByText("Save"));
  await screen.findByText(/current record could not be checked/);
  expect(mountedEditor.sourceReview).toBe(null);
  act(() => mountedEditor.acceptReviewedSource());
  expect(options.value.baseVersion).toBe("source-1");
  expect(screen.getByText("Save")).toBeDisabled();
});

// A failed refresh stays flagged while a review is only open: the person's acceptance (or a newer baseline) clears it.
test("a review the person opens after a failed refresh leaves the record flagged until they accept it", async () => {
  await readyHarness();
  api.get.mockRejectedValueOnce(new Error("offline"));
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "7" } });
  fireEvent.click(screen.getByText("Save"));
  await screen.findByText(/current record could not be checked/);
  api.get.mockResolvedValueOnce({ data: { source_version: "source-post", review: [] } });
  await act(async () => { await mountedEditor.reviewSource(); });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-post", review: [] });
  expect(mountedEditor.sourceError).toMatch(/could not be checked/);
  expect(screen.getByText("Save")).toBeDisabled();
  act(() => mountedEditor.acceptReviewedSource());
  expect(options.value.baseVersion).toBe("source-post");
  expect(mountedEditor.sourceError).toBe("");
  expect(screen.getByText("Save")).not.toBeDisabled();
});

// Accepting the review on show clears only failures older than it.
test("accepting an older review leaves a newer failure flagged", async () => {
  await readyHarness();
  api.get.mockResolvedValueOnce({ data: { source_version: "source-mine", review: [] } });
  await act(async () => { await mountedEditor.reviewSource(); });
  api.get.mockRejectedValueOnce(new Error("offline"));
  await act(async () => { await mountedEditor.reviewSource({ acceptIf: () => true }); });
  expect(mountedEditor.sourceError).toMatch(/could not be checked/);
  act(() => mountedEditor.acceptReviewedSource());
  expect(options.value.baseVersion).toBe("source-mine");
  expect(mountedEditor.sourceError).toMatch(/could not be checked/);
  expect(screen.getByText("Save")).toBeDisabled();
});

// A command in flight is read as it is now, not as at the last render: a caller's review that lands while the command is
// being protected, or once it is sent but before its pending state renders, opens and is never accepted quietly.
test("a caller's review landing while a command is being protected opens and is not accepted", async () => {
  await readyHarness();
  const answer = later(); const keep = later();
  api.get.mockReturnValueOnce(answer.promise);
  preserved.mockReturnValueOnce(keep.promise);
  let c; act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "7" } });
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(preserved).toHaveBeenCalled());
  await act(async () => { answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c; });
  expect(options.value.baseVersion).toBe("source-1");
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });
});

test("a caller's review handled before a sent command's pending state renders opens and is not accepted", async () => {
  await readyHarness();
  const answer = later(); const post = later();
  api.get.mockReturnValueOnce(answer.promise);
  api.post.mockReturnValueOnce(post.promise);
  let c; act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  await act(async () => {
    mountedEditor.execute("save", { feeding: { amount_value: "" } });
    for (let i = 0; i < 1000 && !api.post.mock.calls.length; i++) await new Promise(r => setTimeout(r, 5));
    expect(api.post).toHaveBeenCalledTimes(1);
    answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c;
  });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });
  await act(async () => { post.reject({ response: { data: { detail: { code: "editor_command_rejected" } } } }); });
  await waitFor(() => expect(screen.getByText("clear")).toBeInTheDocument());
  expect(options.value.baseVersion).toBe("source-1");
});

// A review the person retries after one failed clears that failure (a refresh failure needs a newer baseline instead).
test("a review that fails is cleared by a newer review that opens", async () => {
  await readyHarness();
  api.get.mockRejectedValueOnce(new Error("offline"));
  await act(async () => { await mountedEditor.reviewSource(); });
  expect(mountedEditor.sourceError).toMatch(/could not be checked/);
  api.get.mockResolvedValueOnce({ data: { source_version: "source-2", review: [] } });
  await act(async () => { await mountedEditor.reviewSource(); });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-2", review: [] });
  expect(mountedEditor.sourceError).toBe("");
  expect(screen.getByText("Save")).not.toBeDisabled();
});

// Review 9 of 11464378: a refresh closes a review on show that is older than it, whatever newer review failed
// meanwhile, so a version read before the person's own command never becomes their starting version.
const preCommandReviewThenNewerFailure = async (settle, whose) => {
  await readyHarness();
  api.get.mockResolvedValueOnce({ data: { source_version: "source-pre", review: [] } });
  await act(async () => { await mountedEditor.reviewSource(); });
  const own = later(); const newer = later();
  api.get.mockImplementation((path, config) => config?.params?.review ? newer.promise : own.promise);
  const asked = api.get.mock.calls.length;
  fireEvent.change(screen.getByLabelText("raw amount"), { target: { value: "7" } });
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.get.mock.calls.slice(asked).some(([, c]) => !c?.params?.review)).toBe(true));  // the command's own refresh
  let b; act(() => { b = whose === "the person's" ? mountedEditor.reviewSource() : mountedEditor.reviewSource({ acceptIf: () => true }); });
  await act(async () => { newer.reject(new Error("offline")); await b; });
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-pre", review: [] });  // a review that fails closes nothing
  await act(async () => { settle(own); await new Promise(r => setTimeout(r, 20)); });
};
test.each([["fails", "a caller's"], ["succeeds", "a caller's"], ["fails", "the person's"], ["succeeds", "the person's"]])("a review read before the person's own command closes when the refresh after it %s, even after %s newer review failed", async (outcome, whose) => {
  await preCommandReviewThenNewerFailure(own => outcome === "fails" ? own.reject(new Error("offline")) : own.resolve({ data: { source_version: "source-post" } }), whose);
  expect(options.value.baseVersion).toBe(outcome === "fails" ? "source-1" : "source-post");
  expect(mountedEditor.sourceReview).toBe(null);
  act(() => mountedEditor.acceptReviewedSource());
  expect(options.value.baseVersion).toBe(outcome === "fails" ? "source-1" : "source-post");
  expect(mountedEditor.sourceError).toMatch(/could not be checked/);
  expect(screen.getByText("Save")).toBeDisabled();
});

// Review 9 of 11464378: Accept takes only the review the person sees. A click handled after a newer review replaced it,
// before React renders again, accepts nothing; the newer review then renders for them to accept.
test("a click on a review that a newer one replaced before it rendered accepts nothing, and the newer one renders to accept", async () => {
  await readyHarness();
  api.get.mockResolvedValueOnce({ data: { source_version: "source-mine", review: [] } });
  await act(async () => { await mountedEditor.reviewSource(); });
  const answer = later(); api.get.mockReturnValueOnce(answer.promise);
  let c; act(() => { c = mountedEditor.reviewSource({ acceptIf: () => true }); });
  const onScreen = mountedEditor;  // the editor as last rendered, showing the person's review
  expect(onScreen.sourceReview).toEqual({ source_version: "source-mine", review: [] });
  await act(async () => {
    answer.resolve({ data: { source_version: "source-answer", review: [] } }); await c;
    onScreen.acceptReviewedSource();  // the click, handled before React renders the newer review
  });
  expect(options.value.baseVersion).toBe("source-1");
  expect(mountedEditor.sourceReview).toEqual({ source_version: "source-answer", review: [] });
  act(() => mountedEditor.acceptReviewedSource());
  expect(options.value.baseVersion).toBe("source-answer");
  expect(mountedEditor.sourceReview).toBe(null);
});
