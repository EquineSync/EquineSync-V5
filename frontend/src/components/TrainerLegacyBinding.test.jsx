import React from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import TrainerLegacyBinding from './TrainerLegacyBinding';
import {MemoryRouter} from 'react-router-dom';
import {api} from '../lib/api';

let mockUser={id:'trainer',barn_id:'barn',role:'trainer'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockUser})}));
jest.mock('../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>null}}));
let mockOptions;
const mockPreserve=jest.fn(async()=>true),mockComplete=jest.fn(async()=>true);
jest.mock('../hooks/useProtectedDraft',()=>({__esModule:true,default:options=>{mockOptions=options;return {ready:true,status:'ready',preserve:mockPreserve,complete:mockComplete};}}));
const workspace={programs:[{id:'program',name:'My program',trainer_user_id:'trainer',status:'active'}],payers:[{id:'payer',full_name:'Adult payer'}],agreements:[{id:'agreement',program_id:'program',status:'active',versions:[{version:1,status:'accepted',beneficiary_name:'Rider',source_reference:'Contract 123',price_cents:30000,currency:'USD',cadence:'monthly',pricing_disclosure:{hash:'accepted-price',quote:{buyer_price_cents:32100}}}]}]};
const original={invoice:{id:'invoice',invoice_number:'INV-123',owner_id:'payer',beneficiary:{kind:'rider',id:'rider'},status:'open',total:300,currency:'USD',service_from:'2026-10-01',service_through:'2026-10-31'},source_hash:'a'.repeat(64),payee_account_recorded:true,already_bound:false};
const page=()=> <MemoryRouter><TrainerLegacyBinding workspace={workspace} items={[{invoice_id:'invoice',reason:'Needs review'}]} /></MemoryRouter>;
beforeEach(()=>{jest.clearAllMocks();mockUser={id:'trainer',barn_id:'barn',role:'trainer'};mockPreserve.mockResolvedValue(true);mockComplete.mockResolvedValue(true);api.get.mockImplementation(async url=>({data:url.includes('/trainer-legacy/')?original:{source_version:'program-v1'}}));});
async function open(){fireEvent.change(screen.getByLabelText('Legacy invoice program'),{target:{value:'program'}});await waitFor(()=>expect(api.get).toHaveBeenCalledWith('/editor-sources/trainer_legacy_binding',expect.anything()));fireEvent.change(screen.getByLabelText('Older invoice'),{target:{value:'invoice'}});await screen.findByText('INV-123');}
async function completeInputs(){await open();fireEvent.click(screen.getByText('Use this reviewed original'));fireEvent.change(screen.getByLabelText('Accepted terms for the original period'),{target:{value:'agreement:1'}});fireEvent.change(screen.getByLabelText('Original source reference'),{target:{value:'Original invoice source'}});fireEvent.change(screen.getByLabelText('Reason for associating this invoice'),{target:{value:'Verified original record'}});}

test('review and fresh confirmation are required for the exact original without sending a bill',async()=>{
  api.post.mockImplementation(async(url,body)=>({data:{request_id:body.request_id,adapter:'trainer_legacy_binding',action:'legacy_bind',state:'completed',result:{id:'invoice',status:'bound'}}}));
  render(page());await completeInputs();expect(screen.getByText('Save reviewed invoice association')).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/I reviewed this original/));fireEvent.click(screen.getByText('Save reviewed invoice association'));
  await waitFor(()=>expect(mockComplete).toHaveBeenCalled());
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe('/editor-commands/trainer_legacy_binding/legacy_bind');
  expect(api.post.mock.calls[0][1].data).toEqual({target_id:'invoice',payload:{request_id:'replaced-by-command',program_id:'program',agreement_id:'agreement',agreement_version:1,service_from:'2026-10-01',service_through:'2026-10-31',original_source_hash:'a'.repeat(64),source_reference:'Original invoice source',reason:'Verified original record',confirmed:true}});
});

test('a restored draft retains raw evidence but requires current original review and new confirmation',async()=>{
  render(page());await completeInputs();const saved=mockOptions.value;
  fireEvent.click(screen.getByLabelText(/I reviewed this original/));
  api.get.mockImplementation(async url=>({data:url.includes('/trainer-legacy/')?{...original,source_hash:'b'.repeat(64)}:{source_version:'program-v2'}}));
  act(()=>mockOptions.onRestore(saved));
  await screen.findByText(/The original changed since/);
  expect(screen.getByLabelText('Original source reference')).toHaveValue('Original invoice source');
  expect(screen.getByLabelText(/I reviewed this original/)).not.toBeChecked();
  expect(screen.getByText('Save reviewed invoice association')).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
});

test('pending input is frozen and an unknown result checks only its exact receipt',async()=>{
  api.post.mockRejectedValue(new Error('Lost association acknowledgement'));
  render(page());await completeInputs();fireEvent.click(screen.getByLabelText(/I reviewed this original/));fireEvent.click(screen.getByText('Save reviewed invoice association'));
  await screen.findByText('Lost association acknowledgement');
  expect(screen.getByLabelText('Reason for associating this invoice')).toBeDisabled();
  const command=api.post.mock.calls[0][1];
  api.get.mockImplementation(async url=>({data:url.includes('/editor-commands/')?{request_id:command.request_id,adapter:'trainer_legacy_binding',action:'legacy_bind',state:'completed',result:{id:'invoice'}}:{source_version:'program-v2'}}));
  fireEvent.click(screen.getByText('Check saved action'));
  await waitFor(()=>expect(mockComplete).toHaveBeenCalled());expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledWith(`/editor-commands/trainer_legacy_binding/legacy_bind/${command.request_id}`,{_expectedUser:'trainer',_expectedBarn:'barn'});
});

test('late original review cannot display financial details after actor changes',async()=>{
  let resolve;
  api.get.mockImplementation(url=>url.includes('/trainer-legacy/')?new Promise(done=>{resolve=done;}):Promise.resolve({data:{source_version:'program-v1'}}));
  const view=render(page());fireEvent.change(screen.getByLabelText('Legacy invoice program'),{target:{value:'program'}});
  await waitFor(()=>expect(screen.getByLabelText('Older invoice')).toBeEnabled());fireEvent.change(screen.getByLabelText('Older invoice'),{target:{value:'invoice'}});
  await waitFor(()=>expect(resolve).toBeDefined());mockUser={...mockUser,id:'othertrainer'};view.rerender(page());
  await act(async()=>resolve({data:original}));expect(screen.queryByText('INV-123')).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});

test('private draft link mounts only the exact currently owned program',async()=>{
  const view=render(<MemoryRouter initialEntries={['/billing/trainer-agreements?legacyProgram=program']}><TrainerLegacyBinding workspace={workspace} items={[]}/></MemoryRouter>);
  await waitFor(()=>expect(screen.getByLabelText('Older invoice')).toBeEnabled());
  expect(screen.getByLabelText('Legacy invoice program')).toHaveValue('program');
  mockUser={...mockUser,id:'othertrainer'};view.rerender(<MemoryRouter initialEntries={['/billing/trainer-agreements?legacyProgram=program']}><TrainerLegacyBinding workspace={workspace} items={[]}/></MemoryRouter>);
  expect(screen.queryByLabelText('Older invoice')).not.toBeInTheDocument();
});
