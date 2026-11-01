// Owner transparency T3: every care-note input says the owner can read it, and offers a staff note where one can be written.
import React from 'react';
import {render,screen,waitFor} from '@testing-library/react';
let mockActor={id:'groom-1',role:'groom',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({api:{get:jest.fn()},activeBarn:{get:()=>mockActor?.barn_id}}));
import {api} from '../lib/api';
import OwnerReadsHint,{forgetStaffNotesAvailability} from './OwnerReadsHint';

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
