import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
let mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
const mockCopies=new Map(),mockSessions=[];
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
jest.mock('../components/LeaseeGrantsPanel',()=>()=>null);
jest.mock('../components/HorseLedgerAccessPanel',()=>()=>null);
jest.mock('../components/HorseDocumentsSection',()=>()=>null);
jest.mock('../components/EmergencyVetAuthorizationCard',()=>()=>null);
jest.mock('../components/StallRestPanel',()=>()=>null);
jest.mock('../components/CarePlanChangesPanel',()=>()=>null);
jest.mock('../components/ProviderDocumentsList',()=>()=>null);
// Keep the actual recovery hook/provider/navigation contract. This in-memory
// journal double tests component handoff only, not encryption/server custody.
jest.mock('../lib/protectedDraftJournal',()=>({recoveryError:()=> 'Recovery unavailable',ProtectedDraftSession:class{
 constructor(options){this.options=options;this.write=jest.fn(async value=>{mockCopies.set(this.binding,JSON.parse(JSON.stringify(value)));});this.flush=jest.fn(async()=>true);this.mirror=jest.fn();this.retryMirror=jest.fn(async()=>true);mockSessions.push(this);}
 async open(descriptor,user,barn){this.binding=JSON.stringify([user,barn,descriptor]);this.id='private-request';this.key={};this.options.onState({status:'ready'});return mockCopies.has(this.binding)?{restored:true,value:mockCopies.get(this.binding)}:{restored:false};}
 async seal(){this.locked=true;this.key=null;return true;}
 async complete(){this.completed=true;return true;}
}}));
import OwnerCareLedger from './OwnerCareLedger';
import OwnerHorses from './OwnerHorses';
import {InputRecoveryProvider} from '../context/InputRecoveryContext';
import {api} from '../lib/api';
const summary={horse_id:'horse',visible_sections:{identity:{name:'Synthetic Juniper'}},recent_owner_requests:[],training_summary:{}};
function SwitchPurpose(){const navigate=useNavigate();return <><button onClick={()=>navigate('/my-horses/health/horse')}>Open health purpose</button><button onClick={()=>navigate('/my-horses/requests/other')}>Open other horse requests</button><button onClick={()=>navigate('/my-horses/requests/horse')}>Return original requests</button></>;}
const tree=()=> <MemoryRouter initialEntries={['/my-horses/requests/horse']}><InputRecoveryProvider><SwitchPurpose/><Routes>
 <Route path='/my-horses/requests' element={<OwnerHorses purpose='requests'/>}/>
 <Route path='/my-horses/requests/:horseId' element={<OwnerCareLedger purpose='requests'/>}/>
 <Route path='/my-horses/health/:horseId' element={<OwnerCareLedger purpose='health'/>}/>
 </Routes></InputRecoveryProvider></MemoryRouter>;
beforeEach(()=>{jest.clearAllMocks();mockCopies.clear();mockSessions.length=0;mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
 api.get.mockImplementation(path=>Promise.resolve({data:path==='/owner/horses'?{items:[{id:'horse',name:'Synthetic Juniper'}]}:{...summary,horse_id:path.includes('/other/')?'other':'horse'}}));
});
async function open(){fireEvent.click(await screen.findByTestId('owner-request-ask-button'));await waitFor(()=>expect(screen.getByTestId('owner-request-submit')).toBeEnabled());}
async function leaveAndReturn(){fireEvent.click(screen.getByTestId('feature-home-title'));await screen.findByRole('alertdialog');fireEvent.click(screen.getByRole('button',{name:'Save draft'}));fireEvent.click(await screen.findByRole('link',{name:'View requests for Synthetic Juniper'}));await open();}
test('purpose title navigation preserves one private request and restores it on deliberate return without submitting',async()=>{
 render(tree());await open();fireEvent.change(screen.getByTestId('owner-request-drawer-message'),{target:{value:'Unsent care question'}});
 expect(mockSessions).toHaveLength(1);
 await leaveAndReturn();
 expect(screen.getByTestId('owner-request-drawer-message')).toHaveValue('Unsent care question');
 expect(mockSessions[0].flush).toHaveBeenCalled();expect(mockSessions[0].locked).toBe(true);
 expect(api.post).not.toHaveBeenCalled();expect(mockSessions).toHaveLength(2);
});

test('the care-origin title keeps the same private request through guarded care-chooser return',async()=>{
 const careTree=()=> <MemoryRouter initialEntries={['/owner/horses/horse?from=care']}><InputRecoveryProvider><Routes>
  <Route path='/my-horses/care' element={<OwnerHorses care/>}/>
  <Route path='/owner/horses/:horseId' element={<OwnerCareLedger/>}/>
 </Routes></InputRecoveryProvider></MemoryRouter>;
 render(careTree());await open();fireEvent.change(screen.getByTestId('owner-request-drawer-message'),{target:{value:'Unsent care-origin question'}});
 fireEvent.click(screen.getByTestId('feature-home-title'));
 await screen.findByRole('alertdialog');fireEvent.click(screen.getByRole('button',{name:'Save draft'}));
 fireEvent.click(await screen.findByRole('link',{name:'View care for Synthetic Juniper'}));await open();
 expect(screen.getByTestId('owner-request-drawer-message')).toHaveValue('Unsent care-origin question');
 expect(mockSessions[0].flush).toHaveBeenCalled();expect(mockSessions[0].locked).toBe(true);
 expect(mockSessions).toHaveLength(2);expect(api.post).not.toHaveBeenCalled();
});
test('an unresolved existing request survives purpose navigation and checks its original receipt without another POST',async()=>{
 api.post.mockRejectedValue(new Error('Lost response'));
 render(tree());await open();fireEvent.change(screen.getByTestId('owner-request-drawer-message'),{target:{value:'Keep original request'}});
 fireEvent.click(screen.getByTestId('owner-request-submit'));await screen.findAllByText(/request outcome needs confirmation/i);
 const original=api.post.mock.calls[0][1].request_id;
 await leaveAndReturn();
 expect(screen.getByTestId('owner-request-submit')).toHaveTextContent('Check saved request');
 api.get.mockResolvedValueOnce({data:{state:'unknown'}});
 fireEvent.click(screen.getByTestId('owner-request-submit'));
 await waitFor(()=>expect(api.get).toHaveBeenCalledWith(`/horse-ledger/horse/owner-service-requests/create-receipts/${encodeURIComponent(original)}`,expect.objectContaining({_expectedUser:'owner',_expectedBarn:'barn'})));
 expect(api.post).toHaveBeenCalledTimes(1);expect(screen.getByTestId('owner-request-drawer-message')).toHaveValue('Keep original request');
});
test.each(['actor','facility'])('a forced %s change hides the prior draft and does not restore it into another context',async kind=>{
 const view=render(tree());await open();fireEvent.change(screen.getByTestId('owner-request-drawer-message'),{target:{value:'Old actor private text'}});
 mockActor={...mockActor,...(kind==='actor'?{id:'other-owner'}:{barn_id:'other-barn'})};view.rerender(tree());
 expect(screen.queryByTestId('owner-request-drawer-message')).not.toBeInTheDocument();
 await open();expect(screen.getByTestId('owner-request-drawer-message')).toHaveValue('');
 expect(mockSessions[0].locked).toBe(true);expect(api.post).not.toHaveBeenCalled();
});

test.each(['purpose','horse'])('guarded %s navigation retains the old private request without exposing or submitting it in the other view',async kind=>{
 render(tree());await open();fireEvent.change(screen.getByTestId('owner-request-drawer-message'),{target:{value:'Original horse private question'}});
 fireEvent.click(screen.getByRole('button',{name:kind==='purpose'?'Open health purpose':'Open other horse requests'}));
 await screen.findByRole('alertdialog');fireEvent.click(screen.getByRole('button',{name:'Save draft'}));
 await waitFor(()=>expect(mockSessions[0].locked).toBe(true));
 expect(screen.queryByDisplayValue('Original horse private question')).not.toBeInTheDocument();
 if(kind==='horse'){await open();expect(screen.getByTestId('owner-request-drawer-message')).toHaveValue('');}
 else{await screen.findByTestId('owner-purpose-health');expect(screen.queryByTestId('owner-request-ask-button')).not.toBeInTheDocument();expect(mockSessions).toHaveLength(1);}
 fireEvent.click(screen.getByRole('button',{name:'Return original requests'}));
 // A second horse's untouched empty drawer need not prompt a dirty-input guard.
 await open();expect(screen.getByTestId('owner-request-drawer-message')).toHaveValue('Original horse private question');
 expect(api.post).not.toHaveBeenCalled();
});
