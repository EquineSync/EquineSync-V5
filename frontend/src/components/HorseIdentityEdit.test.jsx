// FF-06-R001 (founder C83, C84): the owner's identity edit, and nothing at all while the server's switch is off.
import React from 'react';
import {fireEvent,render,screen,waitFor,within} from '@testing-library/react';
let mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('sonner',()=>({toast:{success:jest.fn(),error:jest.fn()}}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import HorseIdentityEdit from './HorseIdentityEdit';

const fields=['name','breed','color','age','height_hands','microchip_number','tattoo_number','registry_numbers','date_of_birth','sex'];
const reading=(over={})=>({data:{horse_id:'h',name:'Comet',values:{name:'Comet',breed:'Morgan',age:9,date_of_birth:'2015-04-02'},version:3,age_range:null,date_of_birth_precision:'day',
  authority:Object.fromEntries(fields.map(f=>[f,'edit'])),acting:'owner',note_fields:['breed','age','sex','date_of_birth'],notes:[],...over}});
beforeEach(()=>{jest.clearAllMocks();api.get.mockResolvedValue(reading());api.post.mockResolvedValue({data:{}});});

test('with the switch off the panel shows nothing',async()=>{
  api.get.mockRejectedValue({response:{status:404}});
  const {container}=render(<HorseIdentityEdit horseId='h'/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

const asking=(over={})=>reading({acting:null,authority:Object.fromEntries(fields.map(f=>[f,'request'])),...over});
const open={id:'r1',fields:['breed'],updates:{breed:'Arabian'},previous:{breed:'Morgan'},reason:'Registry paper',requester_name:'Tess',requester_user_id:'trainer'};

test('someone who can only see a horse is shown nothing',async()=>{
  api.get.mockResolvedValue(reading({acting:null,authority:Object.fromEntries(fields.map(f=>[f,'none']))}));
  const {container}=render(<HorseIdentityEdit horseId='h'/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalled());
  await waitFor(()=>expect(container).toBeEmptyDOMElement());
});

test('someone who asks always gives a reason, and it goes to the owner',async()=>{
  api.get.mockResolvedValue(asking());
  render(<HorseIdentityEdit horseId='h'/>);
  expect(await screen.findByTestId('identity-ask-note')).toBeInTheDocument();
  fireEvent.change(screen.getByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Registered name'}});
  expect(screen.getByTestId('identity-save')).toHaveTextContent('Send to the Owner');
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/horses/h/identity/requests',{updates:{name:'Star'},reason:'Registered name',operation_id:expect.stringMatching(/^[A-Za-z0-9_-]{1,64}$/),base_version:3}));
});

test('the owner reads a request with both values, and accepts or declines it',async()=>{
  api.get.mockResolvedValue(reading({requests:[open]}));
  render(<HorseIdentityEdit horseId='h'/>);
  const row=await screen.findByTestId('identity-request-r1');
  expect(row).toHaveTextContent('Tess asks to change breed from Morgan to Arabian');
  expect(row).toHaveTextContent('Registry paper');
  fireEvent.click(screen.getByTestId('identity-accept-r1'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/horses/h/identity/requests/r1/accept',{}));
});

test('a request that went stale says so and the list re-reads',async()=>{
  api.get.mockResolvedValue(reading({requests:[open]}));
  api.post.mockRejectedValue({response:{data:{detail:{code:'identity_request_stale',message:"This has changed since the request was made"}}}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.click(await screen.findByTestId('identity-decline-r1'));
  expect(await screen.findByTestId('identity-error')).toHaveTextContent('This has changed since');
  expect(api.get).toHaveBeenCalledTimes(2);
});

test('the person who asked can withdraw, and nobody else in the list can',async()=>{
  mockActor={id:'trainer',role:'trainer',barn_id:'barn'};
  api.get.mockResolvedValue(asking({requests:[open,{...open,id:'r2',requester_user_id:'other'}]}));
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.click(await screen.findByTestId('identity-withdraw-r1'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/horses/h/identity/requests/r1/withdraw',undefined));
  expect(screen.queryByTestId('identity-withdraw-r2')).toBeNull();
  mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
});

test('a name saves with no note, sending only what changed and the version it read',async()=>{
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  expect(screen.queryByTestId('identity-note')).toBeNull();
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/horses/h/identity/edit',{version:3,updates:{name:'Star'},note:'',operation_id:expect.stringMatching(/^[A-Za-z0-9_-]{1,64}$/)}));
});

test('changing the breed asks why, and the note goes with it',async()=>{
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-breed'),{target:{value:'Arabian'}});
  fireEvent.change(await screen.findByTestId('identity-note'),{target:{value:'Registry paper'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post.mock.calls[0][1]).toEqual({version:3,updates:{breed:'Arabian'},note:'Registry paper',operation_id:expect.stringMatching(/^[A-Za-z0-9_-]{1,64}$/)}));
});

test('year only sends the year',async()=>{
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.click(await screen.findByTestId('identity-birth-year'));
  fireEvent.change(screen.getByPlaceholderText('2015'),{target:{value:'2015'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Papers lost'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post.mock.calls[0][1].updates).toEqual({date_of_birth:'2015'}));
});

test('an age range sends low and high, and asks why',async()=>{
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.click(await screen.findByTestId('identity-birth-range'));
  fireEvent.change(screen.getByTestId('identity-birth-low'),{target:{value:'18'}});
  fireEvent.change(screen.getByTestId('identity-birth-high'),{target:{value:'20'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Vet estimate'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post.mock.calls[0][1]).toEqual({version:3,updates:{age_range:{low:'18',high:'20'}},note:'Vet estimate',operation_id:expect.stringMatching(/^[A-Za-z0-9_-]{1,64}$/)}));
});

test('the barn acting for no owner is told so',async()=>{
  api.get.mockResolvedValue(reading({acting:'management_for_no_owner'}));
  render(<HorseIdentityEdit horseId='h'/>);
  expect((await screen.findByTestId('identity-acting-note')).textContent).toContain('No owner is on file');
});

test("the server's refusal is shown, and saved notes are listed",async()=>{
  api.get.mockResolvedValue(reading({notes:[{id:'n',note:'Registry paper',created_at:'2026-11-01T12:00:00Z'}]}));
  api.post.mockRejectedValue({response:{data:{detail:{code:'horse_changed',message:'This horse changed while you were editing.'}}}});
  render(<HorseIdentityEdit horseId='h'/>);
  expect((await screen.findByTestId('identity-notes')).textContent).toContain('Registry paper');
  fireEvent.change(screen.getByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-error')).toHaveTextContent('This horse changed while you were editing.');
});

test('a save beside it re-reads the version and keeps what is being typed',async()=>{
  const {rerender}=render(<HorseIdentityEdit horseId='h' refresh={0}/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  api.get.mockResolvedValue(reading({version:4}));
  rerender(<HorseIdentityEdit horseId='h' refresh={1}/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(2));
  fireEvent.click(await screen.findByTestId('identity-save'));
  await waitFor(()=>expect(api.post.mock.calls[0][1]).toEqual({version:4,updates:{name:'Star'},note:'',operation_id:expect.stringMatching(/^[A-Za-z0-9_-]{1,64}$/)}));
});

test('founder 14b: Closed Detail Requests (Q68) keeps the decided ones, and an asker can open My Requests',async()=>{
  mockActor={id:'trainer',role:'trainer',barn_id:'barn'};
  api.get.mockResolvedValue(reading({acting:null,authority:Object.fromEntries(fields.map(f=>[f,'request'])),requests:[],
    closed_requests:[{id:'hir_9',status:'declined',fields:['breed'],updates:{breed:'Arabian'},previous:{breed:'Morgan'},reason:'Paper',
      created_at:'2026-11-01',decided_at:'2026-11-02',decision_note:'No'}]}));
  render(<HorseIdentityEdit horseId='h'/>);
  const list=await screen.findByTestId('identity-change-requests');
  expect(list).toHaveTextContent('Change breed from Morgan to Arabian.');
  expect(screen.getByTestId('identity-receipt-status-hir_9')).toHaveTextContent('Declined');
  expect(screen.getByTestId('identity-my-requests-link')).toHaveAttribute('href','/my-requests');
  mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
});

// Q68: this list isn't titled "Change Requests", the horse's other request list (OwnerCareLedger.jsx).
test('Q68: the closed list is headed Closed Detail Requests, not Change Requests',async()=>{
  api.get.mockResolvedValue(asking({closed_requests:[{id:'hir_9',status:'approved',fields:['breed'],updates:{breed:'Arabian'},previous:{breed:'Morgan'},
    reason:'Paper',created_at:'2026-11-01',decided_at:'2026-11-02'}]}));
  render(<HorseIdentityEdit horseId='h'/>);
  const list=await screen.findByTestId('identity-change-requests');
  expect(within(list).getByRole('heading',{level:3,name:'Closed Detail Requests'})).toBeInTheDocument();
  expect(screen.queryByRole('heading',{name:'Change Requests'})).not.toBeInTheDocument();
  expect(within(list).queryByText('No closed detail requests yet.')).not.toBeInTheDocument();
});

test('Q68: someone who may ask, with nothing closed yet, reads No closed detail requests yet.',async()=>{
  api.get.mockResolvedValue(asking({closed_requests:[]}));
  render(<HorseIdentityEdit horseId='h'/>);
  const list=await screen.findByTestId('identity-change-requests');
  expect(within(list).getByRole('heading',{level:3,name:'Closed Detail Requests'})).toBeInTheDocument();
  expect(within(list).getByText('No closed detail requests yet.')).toBeInTheDocument();
  expect(screen.queryByText('No decided requests yet.')).not.toBeInTheDocument();
});

test('founder 14b: a saved request the owner was not told about says so, why, and lets the asker try again',async()=>{
  mockActor={id:'trainer',role:'trainer',barn_id:'barn'};
  const waiting={id:'hir_5',status:'pending',fields:['breed'],updates:{breed:'Arabian'},previous:{breed:'Morgan'},reason:'Paper',
    requester_user_id:'trainer',requester_name:'Tess',notification:{state:'not_notified',reason:'no_account'}};
  api.get.mockResolvedValue(reading({acting:null,authority:Object.fromEntries(fields.map(f=>[f,'request'])),requests:[waiting],closed_requests:[]}));
  api.post.mockResolvedValue({data:{id:'hir_5',notification:{state:'notified'}}});
  render(<HorseIdentityEdit horseId='h'/>);
  const told=await screen.findByTestId('identity-not-notified-hir_5');
  expect(told).toHaveTextContent('Request saved. The owner has not been notified.');
  expect(told).toHaveTextContent("The owner doesn't have an EquineSync account we can reach yet.");
  fireEvent.click(screen.getByTestId('identity-notify-hir_5'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/horses/h/identity/requests/hir_5/notify'));
  mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
});

test('founder 14b: someone else\'s request never offers the asker\'s retry',async()=>{
  const waiting={id:'hir_6',status:'pending',fields:['breed'],updates:{breed:'Arabian'},previous:{breed:'Morgan'},reason:'Paper',
    requester_user_id:'someone',requester_name:'Tess',notification:{state:'not_notified',reason:'delivery_failed'}};
  api.get.mockResolvedValue(reading({requests:[waiting],closed_requests:[]}));
  render(<HorseIdentityEdit horseId='h'/>);
  await screen.findByTestId('identity-request-hir_6');
  expect(screen.queryByTestId('identity-notify-hir_6')).toBeNull();
});

test('founder 14b: each reason has its own next step, and a retry that still reaches nobody says so',async()=>{
  const {toast}=require('sonner');
  mockActor={id:'trainer',role:'trainer',barn_id:'barn'};
  const row=(id,reason)=>({id,status:'pending',fields:['breed'],updates:{breed:'Arabian'},previous:{breed:'Morgan'},reason:'Paper',
    requester_user_id:'trainer',requester_name:'Tess',notification:{state:'not_notified',reason}});
  api.get.mockResolvedValue(reading({acting:null,authority:Object.fromEntries(fields.map(f=>[f,'request'])),
    requests:[row('a','no_guardian'),row('b','owner_inactive'),row('c','no_decider')],closed_requests:[]}));
  api.post.mockResolvedValue({data:{notification:{state:'not_notified',reason:'no_guardian'}}});
  render(<HorseIdentityEdit horseId='h'/>);
  expect(await screen.findByTestId('identity-not-notified-a')).toHaveTextContent('no guardian who can decide for them is linked');
  expect(screen.getByTestId('identity-not-notified-b')).toHaveTextContent("The owner's EquineSync account isn't active.");
  expect(screen.getByTestId('identity-not-notified-c')).toHaveTextContent("Nobody who can decide this can be reached yet");
  fireEvent.click(screen.getByTestId('identity-notify-a'));
  await waitFor(()=>expect(toast.error).toHaveBeenCalledWith('Request saved. The owner has not been notified.'));
  mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
});

test("founder answer 18: with the owner unreachable, the profile's manager decides others' requests, never their own",async()=>{
  mockActor={id:'maker',role:'trainer',barn_id:'barn'};
  const row=(id,requester)=>({id,status:'pending',fields:['breed'],updates:{breed:'Arabian'},previous:{breed:'Morgan'},reason:'Paper',
    requester_user_id:requester,requester_name:'Someone',notification:{state:'notified',via:'profile_manager'}});
  api.get.mockResolvedValue(reading({acting:null,authority:Object.fromEntries(fields.map(f=>[f,'request'])),decides_for_owner:true,
    requests:[{...row('theirs','trainer2'),can_decide:true},{...row('mine','maker'),can_decide:false}],closed_requests:[]}));
  render(<HorseIdentityEdit horseId='h'/>);
  expect(await screen.findByTestId('identity-decides-for-owner')).toHaveTextContent("can't be reached in EquineSync, so you decide others' requests");
  expect(screen.getByTestId('identity-accept-theirs')).toBeInTheDocument();
  expect(screen.queryByTestId('identity-accept-mine')).toBeNull();
  mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
});

test('the profile manager reminds a reachable owner, and the request says when (answer 18 part A)',async()=>{
  mockActor={id:'maker',role:'trainer',barn_id:'barn'};
  api.get.mockResolvedValue(asking({requests:[{...open,can_decide:false,can_remind:true}]}));
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.click(await screen.findByTestId('identity-remind-r1'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/horses/h/identity/requests/r1/remind'));
  expect(screen.queryByTestId('identity-accept-r1')).toBeNull();
  api.get.mockResolvedValue(asking({requests:[{...open,can_decide:false,can_remind:true,last_reminded_at:'2026-11-10T04:00:00Z'}]}));
  render(<HorseIdentityEdit horseId='h'/>);
  expect(await screen.findByTestId('identity-reminded-r1')).toHaveTextContent(/^The owner was reminded .+\.$/);
  mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
});

// FF-06-R007: a request carries the operation id it was sent with. Sent again after a lost answer it is the same
// operation, so the server returns the saved request instead of a second one; changing what is asked is a new one.
test('a request sent again after a lost answer is the same operation, and a changed request is a new one',async()=>{
  api.get.mockResolvedValue(asking());
  api.post.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValue({data:{notification:{state:'notified'}}});
  // (a change after a lost answer is a new operation too: the next test)
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Registered name'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-error')).toHaveTextContent("may or may not have been saved. Send it again: it won't be asked twice.");
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  const [first,second]=api.post.mock.calls.map(([,body])=>body.operation_id);
  expect(first).toBeTruthy();
  expect(second).toBe(first);
  fireEvent.change(screen.getByTestId('identity-name'),{target:{value:'Starlight'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1].operation_id).not.toBe(first);
});

const decided={...open,status:'accepted',decided_at:'2026-11-22T06:00:00Z',outcome_notice:{state:'not_notified',reason:'delivery_failed',outcome:'accepted'}};

test('FF-06-R007: the owner sees, apart from the decision, that the person who asked was not told, and tells them again',async()=>{
  api.get.mockResolvedValue(reading({closed_requests:[{...decided,can_retry_outcome_notice:true}]}));
  api.post.mockResolvedValue({data:{outcome_notice:{state:'notified'}}});
  render(<HorseIdentityEdit horseId='h'/>);
  const line=await screen.findByTestId('identity-outcome-not-told-r1');
  expect(line).toHaveTextContent("Tess hasn't been told how this ended. The notice couldn't be sent.");
  expect(screen.getByTestId('identity-receipt-status-r1')).toHaveTextContent('Accepted');
  fireEvent.click(screen.getByTestId('identity-outcome-retry-r1'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/horses/h/identity/requests/r1/outcome-notice'));
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(2));
});

test('FF-06-R007: without the server saying so, no outcome-notice line or retry is offered',async()=>{
  api.get.mockResolvedValue(reading({closed_requests:[{...decided,can_retry_outcome_notice:false}]}));
  render(<HorseIdentityEdit horseId='h'/>);
  await screen.findByTestId('identity-receipt-r1');
  expect(screen.queryByTestId('identity-outcome-not-told-r1')).toBeNull();
  expect(screen.queryByTestId('identity-outcome-retry-r1')).toBeNull();
});

test("FF-06-R007: a request whose notice state never came back is not shown as sent to the owner",async()=>{
  const {toast}=require('sonner');
  api.get.mockResolvedValue(asking());
  api.post.mockResolvedValue({data:{id:'r9',status:'pending',notification:null}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Registered name'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(toast.success).toHaveBeenCalled());
  expect(toast.success).not.toHaveBeenCalledWith('Sent to the owner');
  expect(toast.success).toHaveBeenCalledWith('Request saved. The owner has not been notified.');
});

test('FF-06-R007: changing the request after a lost answer makes it a new operation',async()=>{
  api.get.mockResolvedValue(asking());
  api.post.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValue({data:{notification:{state:'notified'}}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Registered name'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-error')).toBeInTheDocument();
  fireEvent.change(screen.getByTestId('identity-name'),{target:{value:'Starlight'}});   // changed before sending again
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  const [first,second]=api.post.mock.calls.map(([,body])=>body.operation_id);
  expect(first).toBeTruthy();
  expect(second).toBeTruthy();
  expect(second).not.toBe(first);
});

test('FF-06-R007: a request sent again after a lost answer sends what was first sent, even after the horse reloads',async()=>{
  api.get.mockResolvedValue(asking());
  api.post.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValue({data:{notification:{state:'notified'}}});
  const {rerender}=render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Registered name'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-error')).toBeInTheDocument();
  // Someone else changes the colour meanwhile; the page reads the horse again and keeps what is typed here.
  api.get.mockResolvedValue(asking({values:{name:'Comet',breed:'Morgan',age:9,date_of_birth:'2015-04-02',color:'Bay'},version:4,
    closed_requests:[{...decided,id:'r2'}]}));
  rerender(<HorseIdentityEdit horseId='h' refresh={1}/>);
  await screen.findByTestId('identity-receipt-r2');   // the horse as read again is on the page
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
  expect(api.post.mock.calls[1][1]).toMatchObject({updates:{name:'Star'},reason:'Registered name',base_version:3});
});

test("FF-06-R007: a decision whose notice didn't finish sending says they may not have been told",async()=>{
  api.get.mockResolvedValue(reading({closed_requests:[{...decided,outcome_notice:{state:'sending',at:'2026-11-22T06:00:00Z'},can_retry_outcome_notice:true}]}));
  render(<HorseIdentityEdit horseId='h'/>);
  expect(await screen.findByTestId('identity-outcome-not-told-r1')).toHaveTextContent("Tess may not have been told how this ended. Sending the notice didn't finish.");
});

test('FF-06-R007: after a refusal the server confirmed, the next send is a new request against the horse as read again',async()=>{
  api.get.mockResolvedValue(asking());
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'horse_changed',message:'This horse changed while you were asking. Reload it and ask again.'}}}})
    .mockResolvedValue({data:{notification:{state:'notified'}}});
  const {rerender}=render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Registered name'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-error')).toHaveTextContent('This horse changed while you were asking.');
  api.get.mockResolvedValue(asking({version:4,closed_requests:[{...decided,id:'r2'}]}));
  rerender(<HorseIdentityEdit horseId='h' refresh={1}/>);
  await screen.findByTestId('identity-receipt-r2');   // the horse as read again is on the page
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  const [first,second]=api.post.mock.calls.map(([,body])=>body);
  expect(second.operation_id).not.toBe(first.operation_id);
  expect(second).toMatchObject({updates:{name:'Star'},reason:'Registered name',base_version:4});
});

test("FF-06-R007: an answer that says the request may or may not have been saved keeps the same request for the resend",async()=>{
  api.get.mockResolvedValue(asking());
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'identity_request_unknown',message:"The request may or may not have been saved. Send it again: it won't be asked twice."}}}})
    .mockResolvedValue({data:{notification:{state:'notified'}}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Registered name'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-error')).toHaveTextContent('may or may not have been saved');
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
});

// FF-06-R010 (b): the owner's direct change is one intended effect too. Sent again after a lost answer it is the same
// operation; a change that meets a newer version shows what changed beside what was typed, and never puts back a value
// someone else changed.
const LOST_EDIT="The answer didn't arrive, so the change may or may not have been saved. Send it again: it won't be saved twice.";
const CHANGED='This horse changed while you were editing. Reload it and try again.';

test('a direct change sent again after a lost answer is the same operation, and a changed one is new',async()=>{
  api.post.mockRejectedValueOnce(new Error('Network Error'))
    .mockRejectedValueOnce({response:{status:409,data:{detail:{code:'horse_correction_unknown',message:"The correction may or may not have been saved. Check the horse's history before trying again."}}}})
    .mockResolvedValue({data:{}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-error')).toHaveTextContent(LOST_EDIT);
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  await waitFor(()=>expect(screen.getByTestId('identity-error')).toHaveTextContent(LOST_EDIT));
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(3));
  const ids=api.post.mock.calls.map(([,body])=>body.operation_id);
  expect(ids[0]).toMatch(/^[A-Za-z0-9_-]{1,64}$/);
  expect(ids[1]).toBe(ids[0]);
  expect(ids[2]).toBe(ids[0]);
  expect(api.post.mock.calls[2][1]).toEqual(api.post.mock.calls[0][1]);
});

test('a direct change refused for another reason is not sent again as the same operation',async()=>{
  api.post.mockRejectedValueOnce({response:{status:422,data:{detail:'Nothing has changed.'}}}).mockResolvedValue({data:{}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-error')).toHaveTextContent('Nothing has changed.');
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
});

test('a change that met a newer version shows each field changed since beside what was typed, and keeps what was typed',async()=>{
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'horse_changed',message:CHANGED,changed_fields:['name','color'],current:{name:'Nova',color:'grey'}}}}})
    .mockResolvedValue({data:{}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  // The horse as it stands now: someone changed its name and colour.
  api.get.mockResolvedValue(reading({values:{name:'Nova',breed:'Morgan',age:9,color:'grey',date_of_birth:'2015-04-02'},version:5}));
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-error')).toHaveTextContent(CHANGED);
  expect(screen.getByTestId('identity-conflict-name')).toHaveTextContent('Name');
  expect(screen.getByTestId('identity-conflict-name')).toHaveTextContent('Now: Nova');
  expect(screen.getByTestId('identity-conflict-name')).toHaveTextContent('Yours: Star');
  expect(screen.getByTestId('identity-conflict-color')).toHaveTextContent('Now: grey');
  expect(screen.getByTestId('identity-conflict-color')).not.toHaveTextContent('Yours');
  // Read again: the typed name stays; the colour shows the horse as it stands, so it is not sent back.
  await waitFor(()=>expect(screen.getByTestId('identity-color')).toHaveValue('grey'));
  expect(screen.getByTestId('identity-name')).toHaveValue('Star');
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  const {operation_id:id,...body}=api.post.mock.calls[1][1];
  expect(body).toEqual({version:5,updates:{name:'Star'},note:''});
  expect(id).not.toBe(api.post.mock.calls[0][1].operation_id);
});

// Use Theirs is enabled once the horse is read again and what was typed is back over it.
const useTheirs=async()=>{
  const button=await screen.findByTestId('identity-use-theirs');
  await waitFor(()=>expect(button).toBeEnabled());
  fireEvent.click(button);
};
const NOVA={values:{name:'Nova',breed:'Morgan',age:9,date_of_birth:'2015-04-02'},version:4};

test('Use Theirs puts their value in each field changed since, keeps the rest of what was typed and the note, and sends nothing',async()=>{
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'horse_changed',message:CHANGED,changed_fields:['name'],current:{name:'Nova'}}}}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  fireEvent.change(screen.getByTestId('identity-breed'),{target:{value:'Lusitano'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Registry paper'}});
  // The horse as it stands now: someone changed its name.
  api.get.mockResolvedValue(reading(NOVA));
  fireEvent.click(screen.getByTestId('identity-save'));
  await useTheirs();
  expect(screen.getByTestId('identity-name')).toHaveValue('Nova');
  expect(screen.getByTestId('identity-breed')).toHaveValue('Lusitano');
  expect(screen.getByTestId('identity-note')).toHaveValue('Registry paper');
  expect(screen.queryByTestId('identity-conflict')).toBeNull();
  expect(screen.queryByTestId('identity-error')).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
  // What is left is the other change, sent as a new one against the horse as read again.
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  const {operation_id:id,...body}=api.post.mock.calls[1][1];
  expect(body).toEqual({version:4,updates:{breed:'Lusitano'},note:'Registry paper'});
  expect(id).not.toBe(api.post.mock.calls[0][1].operation_id);
});

test('Use Theirs puts their date of birth in place of the range that was typed',async()=>{
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'horse_changed',message:CHANGED,changed_fields:['date_of_birth'],current:{date_of_birth:'2016-05-01'}}}}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.click(await screen.findByTestId('identity-birth-range'));
  fireEvent.change(screen.getByTestId('identity-birth-low'),{target:{value:'18'}});
  fireEvent.change(screen.getByTestId('identity-birth-high'),{target:{value:'20'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Vet estimate'}});
  api.get.mockResolvedValue(reading({values:{name:'Comet',breed:'Morgan',age:9,date_of_birth:'2016-05-01'},version:4}));
  fireEvent.click(screen.getByTestId('identity-save'));
  await useTheirs();
  expect(screen.getByTestId('identity-birth-date')).toHaveValue('2016-05-01');
  expect(screen.queryByTestId('identity-birth-low')).toBeNull();
  expect(screen.getByTestId('identity-save')).toBeDisabled();   // nothing is left to send
  expect(api.post).toHaveBeenCalledTimes(1);
});

test('once Use Theirs leaves nothing typed, a save beside it shows the horse as it stands',async()=>{
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'horse_changed',message:CHANGED,changed_fields:['name'],current:{name:'Nova'}}}}});
  const {rerender}=render(<HorseIdentityEdit horseId='h' refresh={0}/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  api.get.mockResolvedValue(reading(NOVA));
  fireEvent.click(screen.getByTestId('identity-save'));
  await useTheirs();
  expect(screen.getByTestId('identity-name')).toHaveValue('Nova');
  api.get.mockResolvedValue(reading({values:{...NOVA.values,name:'Orion'},version:5}));
  rerender(<HorseIdentityEdit horseId='h' refresh={1}/>);
  await waitFor(()=>expect(screen.getByTestId('identity-name')).toHaveValue('Orion'));
  expect(screen.getByTestId('identity-save')).toBeDisabled();
});

test('a change that met a newer version with no identity field changed since shows no list and no Use Theirs',async()=>{
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'horse_changed',message:CHANGED,changed_fields:[],current:{}}}}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-name'),{target:{value:'Star'}});
  api.get.mockResolvedValue(reading({version:4}));   // a profile edit moved the version; no identity field changed
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-error')).toHaveTextContent(CHANGED);
  await waitFor(()=>expect(screen.getByTestId('identity-save')).toBeEnabled());
  expect(screen.queryByTestId('identity-conflict')).toBeNull();
  expect(screen.queryByTestId('identity-use-theirs')).toBeNull();
  expect(screen.getByTestId('identity-name')).toHaveValue('Star');
  // Save Changes sends what was typed against the horse as read again, as a new change.
  fireEvent.click(screen.getByTestId('identity-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  const {operation_id:id,...body}=api.post.mock.calls[1][1];
  expect(body).toEqual({version:4,updates:{name:'Star'},note:''});
  expect(id).not.toBe(api.post.mock.calls[0][1].operation_id);
});

test('a breed change that met a newer version keeps its note with what was typed',async()=>{
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'horse_changed',message:CHANGED,changed_fields:['breed'],current:{breed:'Arabian'}}}}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.change(await screen.findByTestId('identity-breed'),{target:{value:'Lusitano'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Registry paper'}});
  api.get.mockResolvedValue(reading({values:{name:'Comet',breed:'Arabian',age:9,date_of_birth:'2015-04-02'},version:4}));
  fireEvent.click(screen.getByTestId('identity-save'));
  expect(await screen.findByTestId('identity-conflict-breed')).toHaveTextContent('Now: Arabian');
  expect(screen.getByTestId('identity-conflict-breed')).toHaveTextContent('Yours: Lusitano');
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.getByTestId('identity-breed')).toHaveValue('Lusitano');
  expect(screen.getByTestId('identity-note')).toHaveValue('Registry paper');
});

test('a date of birth that met a newer version reads as the history writes it, beside the range that was typed',async()=>{
  api.post.mockRejectedValueOnce({response:{status:409,data:{detail:{code:'horse_changed',message:CHANGED,changed_fields:['date_of_birth'],current:{date_of_birth:'2016-05-01'}}}}});
  render(<HorseIdentityEdit horseId='h'/>);
  fireEvent.click(await screen.findByTestId('identity-birth-range'));
  fireEvent.change(screen.getByTestId('identity-birth-low'),{target:{value:'18'}});
  fireEvent.change(screen.getByTestId('identity-birth-high'),{target:{value:'20'}});
  fireEvent.change(screen.getByTestId('identity-note'),{target:{value:'Vet estimate'}});
  api.get.mockResolvedValue(reading({values:{name:'Comet',breed:'Morgan',age:9,date_of_birth:'2016-05-01'},version:4}));
  fireEvent.click(screen.getByTestId('identity-save'));
  const row=await screen.findByTestId('identity-conflict-date_of_birth');
  expect(row).toHaveTextContent('Date of birth');
  expect(row).toHaveTextContent('Now: 2016-05-01');
  expect(row).toHaveTextContent('Yours: 18 to 20 years');
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.getByTestId('identity-birth-low')).toHaveValue('18');
  expect(screen.getByTestId('identity-birth-high')).toHaveValue('20');
});
