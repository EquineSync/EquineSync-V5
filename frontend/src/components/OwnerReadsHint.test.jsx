// Owner transparency T3: every care-note input says the owner can read it, and offers a staff note where one can be written.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
let mockActor={id:'groom-1',role:'groom',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('sonner',()=>({toast:{error:jest.fn()}}));
jest.mock('../lib/api',()=>({api:{get:jest.fn()},activeBarn:{get:()=>mockActor?.barn_id}}));
import {api} from '../lib/api';
import {toast} from 'sonner';
import {registerRecoveryLifecycle,setRecoveryLeaveHandler} from '../lib/recoveryLifecycle';
import OwnerReadsHint,{forgetStaffNotesAvailability,openStaffNotes} from './OwnerReadsHint';

const err=(status)=>Object.assign(new Error('x'),{response:{status}});
beforeEach(()=>{jest.clearAllMocks();forgetStaffNotesAvailability();mockActor={id:'groom-1',role:'groom',barn_id:'barn'};});

test('says the owner can read it and links to a staff note when staff notes answer',async()=>{
  api.get.mockResolvedValue({data:{items:[]}});
  render(<OwnerReadsHint horseId='h 1'/>);
  expect(screen.getByTestId('owner-reads-hint')).toHaveTextContent("The horse's owner can read this.");
  const link=await screen.findByTestId('owner-reads-staff-note-link');
  expect(link).toHaveAttribute('href','/horses/h%201?tab=care#staff-notes');
  expect(link).toHaveTextContent('Write a staff note instead.');
  expect(api.get).toHaveBeenCalledWith('/horses/h%201/staff-notes');
});

test('no link where staff notes refuse, fail or answer with something else; the hint stays',async()=>{
  for(const answer of [()=>api.get.mockRejectedValueOnce(err(403)),()=>api.get.mockRejectedValueOnce(err(404)),
                       ()=>api.get.mockRejectedValueOnce(err(500)),()=>api.get.mockResolvedValueOnce({data:{}}),
                       ()=>api.get.mockReturnValueOnce(undefined)]){
    answer();
    const {unmount}=render(<OwnerReadsHint horseId='h1'/>);
    await waitFor(()=>expect(api.get).toHaveBeenCalled());
    await new Promise(r=>setTimeout(r,0));
    expect(screen.getByTestId('owner-reads-hint')).toHaveTextContent("The horse's owner can read this.");
    expect(screen.queryByTestId('owner-reads-staff-note-link')).toBeNull();
    unmount();jest.clearAllMocks();
  }
});

test('one check per person, barn and horse; a failure is asked again',async()=>{
  api.get.mockResolvedValue({data:{items:[]}});
  const {unmount}=render(<><OwnerReadsHint horseId='h1'/><OwnerReadsHint horseId='h1'/></>);
  await waitFor(()=>expect(screen.getAllByTestId('owner-reads-staff-note-link')).toHaveLength(2));
  expect(api.get).toHaveBeenCalledTimes(1);
  unmount();
  mockActor={id:'groom-2',role:'groom',barn_id:'barn'};
  render(<OwnerReadsHint horseId='h1'/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(2));

  forgetStaffNotesAvailability();jest.clearAllMocks();
  api.get.mockRejectedValueOnce(err(500)).mockResolvedValue({data:{items:[]}});
  const first=render(<OwnerReadsHint horseId='h2'/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(1));
  first.unmount();
  render(<OwnerReadsHint horseId='h2'/>);
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(2));
});

test('without a horse or a signed-in person it says so and asks nothing',async()=>{
  render(<OwnerReadsHint/>);
  mockActor=null;
  render(<OwnerReadsHint horseId='h1'/>);
  await new Promise(r=>setTimeout(r,0));
  expect(screen.getAllByTestId('owner-reads-hint')).toHaveLength(2);
  expect(api.get).not.toHaveBeenCalled();
});

test('on the staff-notes page already, the link reloads it rather than changing only the hash behind a drawer',async()=>{
  window.history.replaceState(null,'','/horses/h1?tab=care');
  const href='http://localhost/horses/h1?tab=care#staff-notes';
  const same={currentTarget:{href},button:0,preventDefault:jest.fn()};
  const reload=jest.fn();
  await openStaffNotes(same,reload);
  expect(same.preventDefault).toHaveBeenCalled();
  expect(reload).toHaveBeenCalledTimes(1);
  expect(window.location.hash).toBe('#staff-notes');

  window.history.replaceState(null,'','/horses/h1?tab=care');
  for(const mod of [{metaKey:true},{ctrlKey:true},{shiftKey:true},{altKey:true},{button:1}]){  // new tab keeps working
    const e={currentTarget:{href},button:0,preventDefault:jest.fn(),...mod};const r=jest.fn();
    await openStaffNotes(e,r);
    expect(e.preventDefault).not.toHaveBeenCalled();expect(r).not.toHaveBeenCalled();
  }
  expect(window.location.hash).toBe('');

  window.history.replaceState(null,'','/today');  // from another page the browser follows the link itself
  const other={currentTarget:{href},button:0,preventDefault:jest.fn()};
  const notCalled=jest.fn();
  await openStaffNotes(other,notCalled);
  expect(other.preventDefault).not.toHaveBeenCalled();
  expect(notCalled).not.toHaveBeenCalled();
  window.history.replaceState(null,'','/');
});

test('the rendered link uses that handler',async()=>{
  api.get.mockResolvedValue({data:{items:[]}});
  window.history.replaceState(null,'','/horses/h1?tab=care');
  const quiet=jest.spyOn(console,'error').mockImplementation(()=>{});  // jsdom cannot reload a page
  render(<OwnerReadsHint horseId='h1'/>);
  const link=await screen.findByTestId('owner-reads-staff-note-link');
  expect(fireEvent.click(link,{button:0,metaKey:true})).toBe(true);  // a modified click is left to the browser
  window.history.replaceState(null,'','/horses/h1?tab=care');  // jsdom followed that fragment link itself
  expect(fireEvent.click(link,{button:0})).toBe(false);  // a plain one is taken by openStaffNotes
  await waitFor(()=>expect(window.location.hash).toBe('#staff-notes'));
  quiet.mockRestore();
  window.history.replaceState(null,'','/');
});

const sameEvent=()=>({currentTarget:{href:'http://localhost/horses/h1?tab=care#staff-notes'},button:0,preventDefault:jest.fn()});

test('the reload waits for the app leave dialog; nothing changes until the leave is confirmed',async()=>{
  window.history.replaceState(null,'','/horses/h1?tab=care');
  let confirm=null;
  const off=setRecoveryLeaveHandler((action)=>{confirm=action;return new Promise(()=>{});});
  const reload=jest.fn();
  try{
    openStaffNotes(sameEvent(),reload);
    await new Promise(r=>setTimeout(r,0));
    expect(confirm).toEqual(expect.any(Function));
    expect(reload).not.toHaveBeenCalled();
    expect(window.location.hash).toBe('');
    await confirm();  // the person chose to leave
    expect(reload).toHaveBeenCalledTimes(1);
    expect(window.location.hash).toBe('#staff-notes');
  }finally{off();window.history.replaceState(null,'','/');}
});

test('private input that cannot be sealed keeps the page as it is, and the link says why',async()=>{
  window.history.replaceState(null,'','/horses/h1?tab=care');
  const off=registerRecoveryLifecycle({seal:async()=>false});
  const reload=jest.fn();
  try{
    await expect(openStaffNotes(sameEvent(),reload)).rejects.toThrow('Private recovery needs attention');
    expect(reload).not.toHaveBeenCalled();
    expect(window.location.hash).toBe('');

    api.get.mockResolvedValue({data:{items:[]}});
    render(<OwnerReadsHint horseId='h1'/>);
    fireEvent.click(await screen.findByTestId('owner-reads-staff-note-link'),{button:0});
    await waitFor(()=>expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('Private recovery needs attention')));
    expect(window.location.hash).toBe('');
  }finally{off();window.history.replaceState(null,'','/');}
});
