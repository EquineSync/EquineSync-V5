import React,{useState} from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import useBarnCreation from './useBarnCreation';
import useProtectedDraft from './useProtectedDraft';
import {api} from '../lib/api';
let mockUser={id:'actor',barn_id:'private',role:'horse_owner'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../lib/api',()=>({activeBarn:{get:()=>null},api:{get:jest.fn(),post:jest.fn()}}));
jest.mock('./useProtectedDraft',()=>({__esModule:true,default:jest.fn()}));
let options,preserve,complete,accepted,refused;
function Form(){const [form,setForm]=useState({name:'',kind:'boarding'});const editor=useBarnCreation({form,setForm,enabled:true,onAccepted:accepted,onRefused:refused});return <><input aria-label="Name" value={form.name} onChange={e=>setForm({...form,name:e.target.value})}/><button disabled={editor.disabled} onClick={editor.execute}>Create</button><button onClick={editor.check}>Check</button><p>{editor.error}</p></>;}
beforeEach(()=>{mockUser={id:'actor',barn_id:'private',role:'horse_owner'};preserve=jest.fn().mockResolvedValue(true);complete=jest.fn();accepted=jest.fn();refused=jest.fn();api.get.mockReset();api.post.mockReset();api.get.mockResolvedValue({data:{source_version:'initial'}});useProtectedDraft.mockImplementation(value=>{options=value;return {ready:true,preserve,complete};});api.post.mockImplementation((path,body)=>Promise.resolve({data:{adapter:'care_editor_barn_create',action:'create',state:'completed',request_id:body.request_id,result:{id:'new-barn'}}}));});
test('verified creation retains the original private input without claiming it was cleared',async()=>{render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());fireEvent.change(screen.getByLabelText('Name'),{target:{value:'Interrupted raw input'}});fireEvent.click(screen.getByText('Create'));await screen.findByText(/original private input remains retained/);expect(accepted).toHaveBeenCalledWith({id:'new-barn'});expect(complete).not.toHaveBeenCalled();expect(preserve.mock.calls[0][0].form.name).toBe('Interrupted raw input');});
test('a new barn is sent the zone of the browser creating it',async()=>{const spy=jest.spyOn(Intl,'DateTimeFormat').mockReturnValue({resolvedOptions:()=>({timeZone:'America/Denver'})});render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());fireEvent.change(screen.getByLabelText('Name'),{target:{value:'Hollow Oak'}});fireEvent.click(screen.getByText('Create'));await waitFor(()=>expect(api.post).toHaveBeenCalled());expect(api.post.mock.calls[0][1].data).toEqual({name:'Hollow Oak',facility_type:'boarding',timezone:'America/Denver'});spy.mockRestore();});
test('unknown creation checks its actor receipt without repeating the create action',async()=>{api.post.mockRejectedValue(new Error('response lost'));render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());fireEvent.click(screen.getByText('Create'));await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));const request=api.post.mock.calls[0][1].request_id;api.get.mockResolvedValue({data:{adapter:'care_editor_barn_create',action:'create',state:'completed',request_id:request,result:{id:'new-barn'}}});await act(async()=>fireEvent.click(screen.getByText('Check')));expect(api.post).toHaveBeenCalledTimes(1);expect(accepted).toHaveBeenCalledTimes(1);});
test('restoring a creation draft does not create a facility',async()=>{render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());act(()=>options.onRestore({form:{name:'Draft facility',kind:'training'},baseVersion:'old',pendingCreate:null}));expect(screen.getByLabelText('Name')).toHaveValue('Draft facility');expect(api.post).not.toHaveBeenCalled();});
// Lead, 14 Nov 2026. A creation the server knows did not happen must not lock the person out: before this, the form
// stayed pending for good and every later attempt was refused.
const notCreated=request=>({adapter:'care_editor_barn_create',action:'create',state:'rejected',request_id:request,rejection_code:'module_action_not_applied',requires_source_review:true,message:'Your barn was not created, and nothing was saved. Please try again.'});
test('a creation the server says did not happen is let go, and Create works again with a new request and a fresh source',async()=>{
  api.post.mockImplementationOnce((path,body)=>Promise.resolve({data:notCreated(body.request_id)}));
  api.get.mockResolvedValueOnce({data:{source_version:'initial'}}).mockResolvedValue({data:{source_version:'after-release'}});
  render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText('Name'),{target:{value:'Oak Hill'}});fireEvent.click(screen.getByText('Create'));
  await screen.findByText('Your barn was not created, and nothing was saved. Please try again.');
  expect(accepted).not.toHaveBeenCalled();
  expect(preserve).toHaveBeenLastCalledWith(expect.objectContaining({pendingCreate:null}));
  expect(screen.getByLabelText('Name')).toHaveValue('Oak Hill');
  await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  // The fresh source has loaded by now (Create is enabled again), and the sentence is still on the screen.
  expect(screen.getByText('Your barn was not created, and nothing was saved. Please try again.')).toBeInTheDocument();
  fireEvent.click(screen.getByText('Create'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  const [first,second]=api.post.mock.calls.map(call=>call[1]);
  expect(second.request_id).not.toBe(first.request_id);
  expect(second.base_version).toBe('after-release');
  await waitFor(()=>expect(accepted).toHaveBeenCalledWith({id:'new-barn'}));
});
// Second delta review, 14 Nov 2026: a load of the source already in flight when the creation is released (the Review
// button's, say) must not wipe the sentence when it lands, whichever of the loads finishes last.
test('the sentence saying nothing was saved survives every load of the source, and goes on the next press',async()=>{
  api.post.mockImplementationOnce((path,body)=>Promise.resolve({data:notCreated(body.request_id)}));
  let editor;function Probe(){const [form,setForm]=useState({name:'Oak Hill',kind:'boarding'});editor=useBarnCreation({form,setForm,enabled:true,onAccepted:accepted});return <><button disabled={editor.disabled} onClick={editor.execute}>Create</button><p>{editor.error}</p></>;}
  render(<Probe/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  fireEvent.click(screen.getByText('Create'));
  const sentence='Your barn was not created, and nothing was saved. Please try again.';
  await screen.findByText(sentence);
  await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  await act(async()=>{await editor.reviewSource();await editor.reviewSource();});   // two more loads land
  expect(screen.getByText(sentence)).toBeInTheDocument();
  // The next press: while that request is in flight the old sentence is gone. (Checked here, not after the answer:
  // a confirmed creation shows its own words over anything, which would hide a sentence that was never cleared.)
  let answer;api.post.mockImplementationOnce((path,body)=>new Promise(resolve=>{answer=()=>resolve({data:{adapter:'care_editor_barn_create',action:'create',state:'completed',request_id:body.request_id,result:{id:'new-barn'}}});}));
  fireEvent.click(screen.getByText('Create'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  expect(screen.queryByText(sentence)).not.toBeInTheDocument();
  await act(async()=>{answer();});
  await waitFor(()=>expect(accepted).toHaveBeenCalledWith({id:'new-barn'}));
});
// CodeRabbit, 14 Nov 2026: a load of the source started earlier and finishing later must not put its older version back.
test('an earlier load of the source that finishes last does not replace the later one',async()=>{
  let editor;function Probe(){const [form,setForm]=useState({name:'Oak Hill',kind:'boarding'});editor=useBarnCreation({form,setForm,enabled:true,onAccepted:accepted});return <button disabled={editor.disabled} onClick={editor.execute}>Create</button>;}
  render(<Probe/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  const answers=[];api.get.mockImplementation(()=>new Promise(resolve=>answers.push(version=>resolve({data:{source_version:version}}))));
  let earlier,later;
  await act(async()=>{earlier=editor.reviewSource();later=editor.reviewSource();});
  await act(async()=>{answers[1]('the later read');await later;});
  await act(async()=>{answers[0]('the earlier read');await earlier;});
  fireEvent.click(screen.getByText('Create'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].base_version).toBe('the later read');
});
test('a lost response is let go when its receipt says the creation did not happen',async()=>{
  api.post.mockRejectedValueOnce(new Error('response lost'));
  render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  fireEvent.click(screen.getByText('Create'));await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
  const request=api.post.mock.calls[0][1].request_id;
  api.get.mockImplementation(path=>Promise.resolve({data:path.includes('/editor-commands/')?notCreated(request):{source_version:'after-release'}}));
  await act(async()=>fireEvent.click(screen.getByText('Check')));
  await screen.findByText('Your barn was not created, and nothing was saved. Please try again.');
  await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
});
// Every part of the release is required: anything else that is not a confirmed creation stays held.
test.each([
  ['another rejection code',{rejection_code:'something_else'}],
  ['another request',{request_id:'not-this-request'}],
  ['no source review',{requires_source_review:false}],
  ['another adapter',{adapter:'workspace_module'}],
  ['another action',{action:'request'}],
  ['still pending',{state:'pending'}],
])('a receipt that is neither a confirmed creation nor its release stays held: %s',async(_name,change)=>{
  api.post.mockImplementationOnce((path,body)=>Promise.resolve({data:{...notCreated(body.request_id),...change}}));
  render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  fireEvent.click(screen.getByText('Create'));
  await screen.findByText('The creation outcome is still awaiting confirmation.');
  expect(screen.getByText('Create')).toBeDisabled();
  expect(preserve).not.toHaveBeenCalledWith(expect.objectContaining({pendingCreate:null}));
});
// 21m follow-up (independent review, 16 Nov 2026). A create the server refused before any claim is let go, whichever
// code names the refusal: the editor's command now keeps the two barn-creation refusals' own codes. Held as pending,
// the form would stay disabled and the next press would check a receipt that was never made.
test.each(['editor_command_rejected','horse_owner_cannot_create_barn','trainer_cannot_create_barn'])('a create refused before any claim (%s) is let go, and Create works again',async(code)=>{
  api.post.mockRejectedValueOnce({response:{status:403,data:{detail:{code,message:"This account can't create a barn."}}}});
  render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText('Name'),{target:{value:'Oak Hill'}});
  await act(async()=>fireEvent.click(screen.getByText('Create')));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(1));
  await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  const reads=api.get.mock.calls.length;
  await act(async()=>fireEvent.click(screen.getByText('Create')));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));          // a new create, not a check of a receipt never made
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
  expect(api.get.mock.calls.slice(reads).some(([path])=>String(path).includes('editor-commands'))).toBe(false);
  expect(accepted).toHaveBeenCalledWith({id:'new-barn'});
});

// The lead's reviewer on #1539 (after 78). A refusal that says this KIND of account cannot create a barn means the
// screen's "may create" is out of date: the page is told, so it can read again and show the note instead of the form.
// The editor's general refusal (check the form) says nothing about the account, so the page is not told.
test.each([['horse_owner_cannot_create_barn',1],['trainer_cannot_create_barn',1],['editor_command_rejected',0]])('the page is told when a create is refused as %s: %i time(s)',async(code,times)=>{
  api.post.mockRejectedValueOnce({response:{status:403,data:{detail:{code,message:"This account can't create a barn."}}}});
  render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText('Name'),{target:{value:'Oak Hill'}});
  await act(async()=>fireEvent.click(screen.getByText('Create')));
  await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  expect(refused).toHaveBeenCalledTimes(times);
  expect(accepted).not.toHaveBeenCalled();
});

// After the claim the server releases the same refusal as a receipt saying nothing was made (it answers 200, not an
// error): the page is told then too.
test('the page is told when the server releases a create it claimed',async()=>{
  api.post.mockImplementationOnce((path,body)=>Promise.resolve({data:{...notCreated(body.request_id),message:"A horse owner account can't create a barn."}}));
  render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText('Name'),{target:{value:'Oak Hill'}});fireEvent.click(screen.getByText('Create'));
  await screen.findByText("A horse owner account can't create a barn.");
  expect(refused).toHaveBeenCalledTimes(1);
  expect(accepted).not.toHaveBeenCalled();
});

// The lead's review of #1553. A plan that lapsed since the page loaded is refused 402 before the claim, under the
// editor's general code (core/editor_commands.py rewrites it). The code says "check the form"; the status says the
// account must pay. The attempt is let go as before, and the page is told, so it can read the account again.
test('the page is told when a create is refused for payment, and the attempt is let go',async()=>{
  api.post.mockRejectedValueOnce({response:{status:402,data:{detail:{code:'editor_command_rejected',message:'Add a payment method to start using EquineSync.'}}}});
  render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText('Name'),{target:{value:'Oak Hill'}});
  await act(async()=>fireEvent.click(screen.getByText('Create')));
  await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  expect(refused).toHaveBeenCalledTimes(1);
  expect(preserve).toHaveBeenLastCalledWith(expect.objectContaining({pendingCreate:null}));
  expect(screen.getByText('Add a payment method to start using EquineSync.')).toBeInTheDocument();
  expect(accepted).not.toHaveBeenCalled();
});

// Independent review of this change. After a release the page now reads the signed-in account again (onRefused), and
// that read moves the session's identity version: a request already in flight is then rejected by the api layer. The
// hook's reload of the source, started when the release cleared the version, could be that request. It failed with
// "Current account could not be checked", which took the release sentence's place, and Create stayed disabled. The
// source is read again once the page has finished.
test('a source reload lost while the page reads the account again is made again, and Create comes back',async()=>{
  api.post.mockImplementationOnce((path,body)=>Promise.resolve({data:notCreated(body.request_id)}));
  api.get.mockReset();
  api.get.mockResolvedValueOnce({data:{source_version:'initial'}})
    .mockRejectedValueOnce(new Error('The signed-in account changed.'))      // the reload started during onRefused
    .mockResolvedValue({data:{source_version:'after-release'}});
  refused.mockImplementation(()=>new Promise(resolve=>setTimeout(resolve,20)));   // the page's reads take a moment
  render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText('Name'),{target:{value:'Oak Hill'}});fireEvent.click(screen.getByText('Create'));
  await waitFor(()=>expect(refused).toHaveBeenCalledTimes(1));
  await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  expect(screen.getByText('Your barn was not created, and nothing was saved. Please try again.')).toBeInTheDocument();
  expect(screen.queryByText(/could not be checked/)).toBeNull();
});
// CodeRabbit on #1568. The sentence saying nothing was saved and the source's own error were one field, the error
// first: when the source could not be read again after a release, the person lost the sentence that says what
// happened to their barn. Both are shown.
test('the sentence saying nothing was saved stays when the source cannot be read again',async()=>{
  api.post.mockImplementationOnce((path,body)=>Promise.resolve({data:notCreated(body.request_id)}));
  api.get.mockReset();
  api.get.mockResolvedValueOnce({data:{source_version:'initial'}}).mockRejectedValue(new Error('offline'));
  render(<Form/>);await waitFor(()=>expect(screen.getByText('Create')).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText('Name'),{target:{value:'Oak Hill'}});fireEvent.click(screen.getByText('Create'));
  await waitFor(()=>expect(screen.getByText(/could not be checked/)).toBeInTheDocument());
  expect(screen.getByText(/Your barn was not created, and nothing was saved\. Please try again\./)).toBeInTheDocument();
  expect(screen.getByText('Create')).toBeDisabled();                       // no source version yet: nothing to send
});
