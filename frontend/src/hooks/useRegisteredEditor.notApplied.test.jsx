import React, { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import useRegisteredEditor from "./useRegisteredEditor";
import { api } from "../lib/api";

let mockActor = "actor-a", mockBarn = "barn-a", mockOptions, mockRecovery, mockReal = false;
let mockSession, mockLocalPause, mockMirrorPause, mockMirrorFail = false, mockWrites;
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockBarn } }));
jest.mock("sonner", () => ({ toast: { warning: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: mockActor, barn_id: mockBarn } }) }));
jest.mock("../context/InputRecoveryContext", () => ({ useInputRecovery: () => null }), { virtual: true });
jest.mock("../lib/participantReplyDispatch", () => ({}), { virtual: true });
jest.mock("../lib/recoveryLifecycle", () => ({ registerRecoveryLifecycle: () => () => {} }), { virtual: true });
jest.mock("./useProtectedDraft", () => {
  const actual = jest.requireActual("./useProtectedDraft").default;
  return { __esModule: true, default: options => {
    mockOptions = options;
    return mockReal ? actual(options) : mockRecovery;
  } };
});
jest.mock("../lib/protectedDraftJournal", () => {
  const actual = jest.requireActual("../lib/protectedDraftJournal");
  return { ...actual, ProtectedDraftSession: class extends actual.ProtectedDraftSession {
    constructor(options) {
      super({ ...options, journal: {
        put: async record => { const pause = mockLocalPause; mockLocalPause = null; if (pause) await pause.promise;
          mockWrites.push({ ...record }); return []; }, acknowledge: async record => { mockWrites.push({ ...record }); },
      }, api: { put: async (path, body) => {
        const pause = mockMirrorPause; mockMirrorPause = null; if (pause) await pause.promise;
        if (mockMirrorFail) throw new Error("Synthetic account unavailable");
        return { data: { revision: body.expected_revision + 1 } };
      } } });
      mockSession = this;
    }
    async open(descriptor, user, barn) {
      this.descriptor = descriptor; this.expectedUser = user; this.expectedBarn = barn;
      this.id = "synthetic-draft"; this.binding = { draft_id: this.id, user_id: user, barn_id: barn, ...descriptor };
      this.revision = 0; this.key = await actual.importDraftKey(btoa(String.fromCharCode(...new Uint8Array(32))));
      return { restored: false };
    }
    reportBranch() {} // Cross-tab broadcast is outside this one-writer fixture.
  } };
});
jest.mock("./useOperationalRecovery", () => {
  const React = require("react");
  return { operationError: error => error?.message || "Unknown",
    useOperationalContext: onLock => {
      const [locked, setLocked] = React.useState(false), initial = React.useRef(JSON.stringify([mockActor,mockBarn]));
      const callback = React.useRef(onLock); callback.current = onLock;
      const key = JSON.stringify([mockActor,mockBarn]);
      const lock = React.useCallback(() => { setLocked(true); callback.current(); }, []);
      React.useEffect(() => { if (initial.current !== key && !locked) lock(); }, [key,lock,locked]);
      return { user: { id: mockActor }, barnId: mockBarn, locked, lock, requestConfig: {},
        capture: () => () => !locked && key === JSON.stringify([mockActor,mockBarn]) };
    } };
});

const message = "Nothing was saved by this action. Submit it again.";
const attempt = () => ({ request_id: "original-attempt", action: "save", state: "unknown" });
const saved = (pending = attempt(), baseVersion = "original-baseline") => ({ form: { text: "retained" }, baseVersion, pendingCreate: pending });
const envelope = (id = "original-attempt") => ({ state: "rejected", request_id: id, adapter: "synthetic_admin", action: "save",
  rejection_code: "command_not_applied", retry_with_new_request: true, message });
const deferred = () => { let resolve, reject; const promise = new Promise((r,j) => { resolve=r; reject=j; }); return { promise, resolve, reject }; };
let editor, rejected, success;
function Harness({ subject = "subject", base = "render-baseline", domain = false, adapter = "synthetic_admin" }) {
  const [form,setForm] = useState({ text:"retained" });
  editor = useRegisteredEditor({ adapter,subjectId:subject,baseVersion:base,form,setForm,emptyForm:{text:""},
    onRejected:rejected,onSuccess:success,retainOriginalScope:domain,validateDomainResult:()=>true });
  return <><input aria-label="draft" value={form.text || ""} onChange={event=>setForm({text:event.target.value})}/>
    <output data-testid="pending">{JSON.stringify(editor.pendingAttempt)}</output><output data-testid="error">{editor.error}</output>
    <output data-testid="ready">{String(editor.recovery.ready)}</output>
    <button onClick={()=>editor.execute("save",form,"explicit-baseline")}>Submit</button><button onClick={editor.check}>Check</button></>;
}
async function restore(value = saved()) { await act(async () => { mockOptions.onRestore(value); }); }
async function check() { await act(async () => { await editor.check(); }); }
beforeEach(() => {
  mockActor="actor-a";mockBarn="barn-a";mockReal=false;mockSession=null;mockLocalPause=null;mockMirrorPause=null;mockMirrorFail=false;mockWrites=[];
  rejected=jest.fn();success=jest.fn();api.get.mockReset();api.post.mockReset();
  mockRecovery={ready:true,preserve:jest.fn().mockResolvedValue(true),complete:jest.fn()};
  const crypto = require("crypto").webcrypto;
  Object.defineProperty(globalThis,"crypto",{ configurable:true,value:crypto });
  globalThis.TextEncoder=require("util").TextEncoder;globalThis.TextDecoder=require("util").TextDecoder;
});

test.each(["request_id","adapter","action","extra","result","proof","false","number","missing_flag","message","domain"])("U01 strict public envelope holds %s",async field=>{
  render(<Harness domain={field==="domain"}/>);
  const a=attempt();if(field==="domain")a.original_scope={actor_id:mockActor,barn_id:mockBarn};
  await restore(saved(a));const response=envelope();
  if(["request_id","adapter","action","message"].includes(field))response[field]="wrong";
  else if(["extra","result","proof"].includes(field))response[field]={private:"no"};
  else if(field==="false")response.retry_with_new_request=false;
  else if(field==="number")response.retry_with_new_request=1;
  else if(field==="missing_flag")delete response.retry_with_new_request;
  api.get.mockResolvedValue({data:response});await check();
  expect(editor.pending).toBe(true);expect(rejected).not.toHaveBeenCalled();expect(mockRecovery.preserve).not.toHaveBeenCalled();
});

test("U02 acknowledge exact saved draft before clear and callback; no success or automatic post",async()=>{
  const pause=deferred();mockRecovery.preserve.mockReturnValueOnce(pause.promise);
  render(<Harness/>);await restore();api.get.mockResolvedValue({data:envelope()});
  let checking;act(()=>{checking=editor.check();});await waitFor(()=>expect(mockRecovery.preserve).toHaveBeenCalledTimes(1));
  expect(editor.pending).toBe(true);expect(rejected).not.toHaveBeenCalled();
  expect(mockRecovery.preserve).toHaveBeenCalledWith(saved(null),{accountAcknowledgement:true});
  await act(async()=>{pause.resolve(true);await checking;});
  expect(editor.pending).toBe(false);expect(rejected).toHaveBeenCalledTimes(1);expect(editor.error).toBe(message);
  expect(screen.getByLabelText("draft")).toHaveValue("retained");expect(success).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
  expect(mockOptions.value).toEqual(saved(null));
});

test("U02b the answer that asks for a review of the record releases the action too, and its own words are shown",async()=>{
  const review="Nothing was saved by this action. Review the current records before another.";
  render(<Harness/>);await restore();api.get.mockResolvedValue({data:{...envelope(),message:review}});await check();
  expect(editor.pending).toBe(false);expect(rejected).toHaveBeenCalledTimes(1);expect(editor.error).toBe(review);
  expect(screen.getByLabelText("draft")).toHaveValue("retained");expect(success).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
});

// G5: the facility edit's own words for an edit a later save overtook are accepted for that adapter only.
const facilityWords="This facility was changed after you opened it, so your edit was not saved. Reload the facility and make your edit again.";
test("U02c the facility edit's own words release the facility edit, and are shown",async()=>{
  render(<Harness adapter="admin_facility_editor"/>);await restore();
  api.get.mockResolvedValue({data:{...envelope(),adapter:"admin_facility_editor",message:facilityWords}});await check();
  expect(editor.pending).toBe(false);expect(rejected).toHaveBeenCalledTimes(1);expect(editor.error).toBe(facilityWords);
  expect(screen.getByLabelText("draft")).toHaveValue("retained");expect(success).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
});
test.each(["synthetic_admin","admin_facility_status_editor","admin_support_editor"])("U02d the facility edit's words keep another adapter's action held: %s",async adapter=>{
  render(<Harness adapter={adapter}/>);await restore();
  api.get.mockResolvedValue({data:{...envelope(),adapter,message:facilityWords}});await check();
  expect(editor.pending).toBe(true);expect(rejected).not.toHaveBeenCalled();expect(mockRecovery.preserve).not.toHaveBeenCalled();
});

test.each([false,undefined,"reject"])("U03 unconfirmed preservation retains the attempt: %p",async mode=>{
  mockRecovery.preserve.mockImplementationOnce(()=>mode==="reject"?Promise.reject(new Error("save failed")):Promise.resolve(mode));
  render(<Harness/>);await restore();api.get.mockResolvedValue({data:envelope()});await check();
  expect(editor.pending).toBe(true);expect(rejected).not.toHaveBeenCalled();expect(mockRecovery.preserve.mock.calls.at(-1)[0]).toEqual(saved());
  await check();expect(api.get.mock.calls.at(-1)[0]).toContain("original-attempt");expect(api.post).not.toHaveBeenCalled();
});

test.each(["subject","barn","actor"])("U04 context %s changes while saving cannot clear or show retry",async kind=>{
  const pause=deferred();mockRecovery.preserve.mockReturnValueOnce(pause.promise);const view=render(<Harness/>);await restore();
  api.get.mockResolvedValue({data:envelope()});let checking;act(()=>{checking=editor.check();});
  await waitFor(()=>expect(mockRecovery.preserve).toHaveBeenCalledTimes(1));
  if(kind==="barn")mockBarn="other";if(kind==="actor")mockActor="other";
  view.rerender(<Harness subject={kind==="subject"?"other":"subject"}/>);
  await act(async()=>{pause.resolve(true);await checking;});
  expect(rejected).not.toHaveBeenCalled();expect(editor.error).not.toBe(message);expect(editor.locked).toBe(true);
});

test.each(["response","preserve"])("U05 same-looking replacement before %s invalidates exact attempt",async stage=>{
  const pause=deferred();render(<Harness/>);await restore();
  if(stage==="response")api.get.mockReturnValue(pause.promise);else{api.get.mockResolvedValue({data:envelope()});mockRecovery.preserve.mockReturnValueOnce(pause.promise);}
  let checking;act(()=>{checking=editor.check();});
  await waitFor(()=>expect(stage==="response"?api.get:mockRecovery.preserve).toHaveBeenCalledTimes(1));
  await restore(saved({...attempt()}));const replacement=editor.pendingAttempt;
  await act(async()=>{pause.resolve(stage==="response"?{data:envelope()}:true);await checking;});
  expect(editor.pendingAttempt).toBe(replacement);expect(rejected).not.toHaveBeenCalled();expect(editor.error).not.toBe(message);
});

test("U06 fresh actual explicit baseline survives rerender before rejection",async()=>{
  const pause=deferred();api.post.mockReturnValue(pause.promise);const view=render(<Harness/>);
  let posting;act(()=>{posting=editor.execute("save",{text:"retained"},"explicit-baseline");});
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));const id=api.post.mock.calls[0][1].request_id;
  view.rerender(<Harness base="new-render-baseline"/>);
  await act(async()=>{pause.resolve({data:envelope(id)});await posting;});
  expect(mockRecovery.preserve.mock.calls.at(-1)[0].baseVersion).toBe("explicit-baseline");expect(editor.pending).toBe(false);
});

test.each([undefined,null,"",123])("U07 missing/unusable restored baseline holds: %p",async baseline=>{
  render(<Harness/>);const value=saved();value.baseVersion=baseline;await restore(value);
  api.get.mockResolvedValue({data:envelope()});await check();expect(editor.pending).toBe(true);expect(mockRecovery.preserve).not.toHaveBeenCalled();
});

test("U08 deliberate next submission creates a fresh request, no success cache",async()=>{
  api.post.mockImplementation(async(path,body)=>({data:envelope(body.request_id)}));render(<Harness/>);
  await act(async()=>{await editor.execute("save",{text:"retained"});});
  expect(api.post).toHaveBeenCalledTimes(1);expect(rejected).toHaveBeenCalledTimes(1);
  await act(async()=>{await editor.execute("save",{text:"retained"});});
  expect(api.post).toHaveBeenCalledTimes(2);expect(api.post.mock.calls[0][1].request_id).not.toBe(api.post.mock.calls[1][1].request_id);
  expect(rejected).toHaveBeenCalledTimes(2);expect(success).not.toHaveBeenCalled();
});

test.each(["throw","replacement"])("U09 callback %s cannot overwrite another attempt or create success",async mode=>{
  render(<Harness/>);await restore();rejected.mockImplementation(()=>{
    if(mode==="throw")throw new Error("callback failure");
    mockOptions.onRestore(saved({request_id:"replacement",action:"save",state:"unknown"}));
    editor.setError("replacement message");
  });api.get.mockResolvedValue({data:envelope()});await check();
  expect(rejected).toHaveBeenCalledTimes(1);expect(success).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
  expect(editor.error).toBe(mode==="throw"?message:"replacement message");
  if(mode==="replacement")expect(editor.pendingAttempt.request_id).toBe("replacement");
});

async function realReady(){mockReal=true;render(<Harness/>);await waitFor(()=>expect(editor.recovery.ready).toBe(true));await restore();
  await act(async()=>{await mockSession.synchronize();});}

test("U02 real journal older queued local write cannot overtake terminal preservation or stale render",async()=>{
  await realReady();const pause=deferred();mockLocalPause=pause;let oldWrite;
  act(()=>{oldWrite=mockSession.write(saved());});await Promise.resolve();
  api.get.mockResolvedValue({data:envelope()});let checking;act(()=>{checking=editor.check();});
  await waitFor(()=>expect(mockSession.latest.pendingCreate).toBe(null));expect(editor.pending).toBe(true);
  await act(async()=>{pause.resolve();await oldWrite;await checking;});
  await act(async()=>{await mockSession.synchronize();});
  expect(editor.pending).toBe(false);expect(mockSession.latest).toEqual(saved(null));expect(mockSession.record.acknowledged).toBe(true);
  expect(mockOptions.value).toEqual(saved(null));expect(rejected).toHaveBeenCalledTimes(1);
});

test("U02 real old mirror acknowledgement rebases only the latest clearing snapshot",async()=>{
  await realReady();const pause=deferred();mockMirrorPause=pause;
  await act(async()=>{await mockSession.write(saved());});
  api.get.mockResolvedValue({data:envelope()});let checking;act(()=>{checking=editor.check();});
  await waitFor(()=>expect(mockSession.latest.pendingCreate).toBe(null));expect(rejected).not.toHaveBeenCalled();
  await act(async()=>{pause.resolve();await checking;await mockSession.synchronize();});
  expect(mockSession.latest).toEqual(saved(null));expect(mockSession.record.acknowledged).toBe(true);expect(rejected).toHaveBeenCalledTimes(1);
});

test("U03 real finite account synchronization failure holds input and original marker",async()=>{
  await realReady();mockMirrorFail=true;api.get.mockResolvedValue({data:envelope()});await check();
  expect(editor.pending).toBe(true);expect(mockSession.latest).toEqual(saved());expect(rejected).not.toHaveBeenCalled();
});

test("U04 real seal during preservation cannot authorize release",async()=>{
  await realReady();const pause=deferred();mockMirrorPause=pause;api.get.mockResolvedValue({data:envelope()});
  let checking;act(()=>{checking=editor.check();});await waitFor(()=>expect(mockSession.latest.pendingCreate).toBe(null));
  await act(async()=>{await mockSession.seal();pause.resolve();await checking;});
  expect(editor.pending).toBe(true);expect(rejected).not.toHaveBeenCalled();expect(editor.error).not.toBe(message);
});

test("U05 real user edit during acknowledgement is retained with held original attempt",async()=>{
  await realReady();const pause=deferred();mockMirrorPause=pause;api.get.mockResolvedValue({data:envelope()});
  let checking;act(()=>{checking=editor.check();});await waitFor(()=>expect(mockSession.latest.pendingCreate).toBe(null));
  fireEvent.change(screen.getByLabelText("draft"),{target:{value:"newer typed input"}});
  await act(async()=>{pause.resolve();await checking;await mockSession.synchronize();});
  expect(screen.getByLabelText("draft")).toHaveValue("newer typed input");expect(editor.pending).toBe(true);
  expect(mockSession.latest).toEqual({...saved(),form:{text:"newer typed input"}});expect(rejected).not.toHaveBeenCalled();
});

test("U05 stale malformed D07 echo cannot replace a newer attempt's message",async()=>{
  const pause=deferred();render(<Harness/>);await restore();api.get.mockReturnValue(pause.promise);
  let checking;act(()=>{checking=editor.check();});await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(1));
  await restore(saved({...attempt()}));act(()=>editor.setError("new attempt message"));const replacement=editor.pendingAttempt;
  await act(async()=>{pause.resolve({data:{...envelope(),request_id:"wrong"}});await checking;});
  expect(editor.pendingAttempt).toBe(replacement);expect(editor.error).toBe("new attempt message");
  expect(mockRecovery.preserve).not.toHaveBeenCalled();expect(rejected).not.toHaveBeenCalled();
});
