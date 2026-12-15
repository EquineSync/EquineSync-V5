import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
let mockActor = { id: "owner", role: "horse_owner", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/HorseDocumentsSection", () => () => <section>Existing horse documents</section>);
jest.mock("../components/EmergencyVetAuthorizationCard", () => () => null);
jest.mock("../components/HealthReviewGrantToggle", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/CarePlanChangesPanel", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => <section>Existing provider documents</section>);
jest.mock("../components/DocumentHandoffsReceived", () => () => null);   // reads on its own; its own tests cover it
import OwnerCareLedger from "./OwnerCareLedger";
import OwnerHorses from "./OwnerHorses";
import { OWNER_NAVIGATION, INDIVIDUAL_OWNER_NAVIGATION } from "../lib/roleNavigation";
import { featureHomeForPath } from "../lib/featureHomes";
import { api } from "../lib/api";
const data = () => ({ horse_id: "horse", care_status: "all_clear", summary_cards: [],
  visible_sections: { identity: { name: "Synthetic Juniper" }, health: {wellness_latest:{score:0,status:false,summary:"Recorded health fact"}}, riding_training:{structured:{discipline:"Dressage",trainer_notes:"PRIVATE TRAINER NOTE"}} },
  training_summary: { recent_training:[{id:"shared",exercises:"Shared transitions",homework:"Shared homework",notes:"PRIVATE SESSION NOTE",cancelled:true}] },
  recent_owner_requests:[{id:"request",message:"My care question",status:"in_progress",staff_note:"Manager recorded reply",created_at:"2026-10-19T00:00:00Z"}] });
const detail = purpose => <MemoryRouter initialEntries={[`/my-horses/${purpose}/horse`]}><Routes><Route path="/my-horses/:purpose/:horseId" element={<OwnerCareLedger purpose={purpose} />} /></Routes></MemoryRouter>;
beforeEach(() => { jest.clearAllMocks(); mockActor={id:"owner",role:"horse_owner",barn_id:"barn"}; api.get.mockResolvedValue({data:data()}); });
test.each([[OWNER_NAVIGATION],[INDIVIDUAL_OWNER_NAVIGATION]])("the three owner labels promise distinct purposeful paths", nav => {
  const items=nav.flatMap(group=>group.items);
  expect(items.filter(i=>['Training Notes','Health','Requests'].includes(i.label)).map(i=>[i.label,i.to])).toEqual([
    ['Training Notes','/my-horses/training'],['Health','/my-horses/health'],['Requests','/my-horses/requests']
  ]);
});
test("training chooser deliberately links the exact horse into training", async () => {
  api.get.mockResolvedValue({data:{items:[{id:'owned horse/?%雪',name:'Synthetic Juniper'}]}});
  render(<MemoryRouter initialEntries={['/my-horses/training']}><OwnerHorses purpose="training" /></MemoryRouter>);
  expect(await screen.findByRole('link',{name:'View training notes for Synthetic Juniper'})).toHaveAttribute('href','/my-horses/training/owned%20horse%2F%3F%25%E9%9B%AA');
  expect(screen.getByRole('heading',{level:1})).toHaveTextContent('Training Notes');
  expect(api.post).not.toHaveBeenCalled();
});
test("health purpose delivers known health and existing documents, without unrelated training or request controls",async()=>{
  render(detail('health')); await screen.findByText('Recorded health fact');
  expect(screen.getByRole('heading',{level:1})).toHaveTextContent('Health');
  expect(screen.getByText('Synthetic Juniper')).toBeInTheDocument();
  expect(screen.getByText('0',{exact:true})).toBeInTheDocument();
  expect(screen.getByText('No',{exact:true})).toBeInTheDocument();
  expect(screen.getByText('Existing horse documents')).toBeInTheDocument();
  fireEvent.click(await screen.findByRole('button', { name: 'Refresh health' }));
  await screen.findByRole('button', { name: 'Refresh health' });
  expect(api.get.mock.calls.some(([url]) => url === '/horses/horse/training-updates')).toBe(false);
  expect(screen.queryByText(/Shared transitions/)).not.toBeInTheDocument();
  expect(screen.queryByTestId('owner-request-ask-button')).not.toBeInTheDocument();
});
test("requests purpose shows recent own requests and the manager's existing returned note",async()=>{
  render(detail('requests'));await screen.findByText('My care question');
  expect(screen.getByText('Manager recorded reply')).toBeInTheDocument();
  expect(screen.getByText(/up to 10 recent/i)).toBeInTheDocument();
  expect(screen.getByRole('heading',{level:1})).toHaveTextContent('Requests');
  expect(screen.queryByText(/Shared transitions/)).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
test("purpose detail title and Back return to that purpose's chooser",async()=>{
  render(detail('training'));await screen.findByText(/Shared transitions/);
  expect(screen.getByTestId('feature-home-title')).toHaveAttribute('href','/my-horses/training');
  expect(screen.getByRole('link',{name:'Back to Training Notes'})).toHaveAttribute('href','/my-horses/training');
  expect(featureHomeForPath('/my-horses/health/horse')).toBe('/my-horses/health');
});

test.each(['health','requests'])('%s chooser keeps the purpose after deliberate horse selection',async purpose=>{
  api.get.mockResolvedValue({data:{items:[{id:'horse',name:'Synthetic Juniper'}]}});
  render(<MemoryRouter initialEntries={[`/my-horses/${purpose}`]}><OwnerHorses purpose={purpose} /></MemoryRouter>);
  const name=purpose==='health'?'View health for Synthetic Juniper':'View requests for Synthetic Juniper';
  expect(await screen.findByRole('link',{name})).toHaveAttribute('href',`/my-horses/${purpose}/horse`);
  expect(api.get).toHaveBeenCalledWith('/owner/horses',expect.objectContaining({_expectedUser:'owner',_expectedBarn:'barn'}));
});
test('training delivers only the returned shared projection and known riding fields, including recorded zero',async()=>{
  const value=data();value.training_summary.recent_training[0].rating=0;api.get.mockResolvedValue({data:value});
  render(detail('training'));await screen.findByTestId('owner-purpose-training');
  expect(screen.getByText(/Shared transitions/)).toBeInTheDocument();
  expect(screen.getByText(/Rating 0\/10/)).toBeInTheDocument();
  expect(screen.getByText('Cancelled',{exact:true})).toBeInTheDocument();
  expect(screen.getByText('Dressage')).toBeInTheDocument();
  expect(screen.queryByText(/PRIVATE/)).not.toBeInTheDocument();
  expect(screen.queryByText('Recorded health fact')).not.toBeInTheDocument();
  expect(screen.queryByTestId('owner-request-ask-button')).not.toBeInTheDocument();
  expect(screen.getByRole('link',{name:'View full horse care'})).toHaveAttribute('href','/owner/horses/horse?from=training');
  expect(api.post).not.toHaveBeenCalled();
});
function mockTrainingSummary(summary) {
  api.get.mockImplementation(async (path, config) => {
    if (path === '/horse-ledger/horse/owner-summary') return summary();
    if (path === '/horses/horse/training-updates' && config?.params?.view === 'family') {
      return { data: { horse_id: 'horse', items: [] } };
    }
    if (path === '/horse-stays/capabilities') return { data: { available: false } };
    throw new Error(`Unexpected read ${path}`);
  });
}

test('training loading, returned empty and failure remain distinct',async()=>{
  const emptyLogs = 'No shared training logs, lesson summaries or plan summaries were returned for this horse.';
  let finish;
  const summary = jest.fn().mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockRejectedValueOnce({ response: { status: 503 } })
    .mockResolvedValueOnce({ data: data() })
    .mockRejectedValueOnce({ response: { status: 403 } });
  mockTrainingSummary(summary);
  const view=render(detail('training'));
  expect(screen.getByTestId('owner-care-loading')).toBeInTheDocument();
  expect(screen.queryByText(emptyLogs)).not.toBeInTheDocument();
  await act(async()=>finish({data:{...data(),training_summary:{}}}));
  expect(screen.getByText(emptyLogs)).toBeInTheDocument();
  expect(await screen.findByText('No training program updates have been shared here.')).toBeInTheDocument();
  view.unmount();
  render(detail('training'));
  expect(await screen.findByRole('alert')).toHaveTextContent("This horse's care could not be loaded.");
  expect(screen.queryByText(emptyLogs)).toBeNull();
  expect(screen.queryByText('No training program updates have been shared here.')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
  expect(await screen.findByText(/Shared transitions/)).toBeVisible();
  expect(await screen.findByText('No training program updates have been shared here.')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Refresh training notes' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('unavailable');
  expect(screen.queryByText(/Shared transitions/)).toBeNull();
  expect(screen.queryByText('No training program updates have been shared here.')).toBeNull();
  expect(screen.queryByText(emptyLogs)).not.toBeInTheDocument();
  expect(screen.queryByText('All clear',{exact:true})).not.toBeInTheDocument();
});
test('current-purpose retry reads the same exact authorized horse',async()=>{
  api.get.mockRejectedValueOnce(new Error('unavailable'));render(detail('health'));
  await screen.findByRole('alert');api.get.mockResolvedValue({data:data()});
  fireEvent.click(screen.getByRole('button',{name:'Try again'}));
  await screen.findByText('Recorded health fact');
  expect(api.get).toHaveBeenLastCalledWith('/horse-ledger/horse/owner-summary',expect.objectContaining({_expectedUser:'owner',_expectedBarn:'barn'}));
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});
test('a later denial wins over an earlier successful purpose refresh',async()=>{
  let oldRead;
  mockTrainingSummary(jest.fn().mockResolvedValueOnce({ data: data() })
    .mockImplementationOnce(() => new Promise(resolve => { oldRead = resolve; }))
    .mockRejectedValueOnce({ response: { status: 404 } }));
  render(detail('training'));await screen.findByText(/Shared transitions/);
  fireEvent.click(screen.getByRole('button',{name:'Refresh training notes'}));
  await act(async()=>window.dispatchEvent(new Event('focus')));
  expect(await screen.findByRole('alert')).toHaveTextContent('unavailable');
  await act(async()=>oldRead({data:data()}));
  expect(screen.queryByText(/Shared transitions/)).not.toBeInTheDocument();
  expect(screen.getByRole('link',{name:'Back to Training Notes'})).toHaveAttribute('href','/my-horses/training');
});
test.each(['actor','facility'])('forced %s change seals purpose data before a new scoped read',async kind=>{
  const view=render(detail('health'));await screen.findByText('Recorded health fact');
  api.get.mockImplementation(()=>new Promise(()=>{}));
  mockActor={...mockActor,...(kind==='actor'?{id:'different-owner'}:{barn_id:'different-barn'})};
  view.rerender(detail('health'));
  expect(screen.queryByText('Recorded health fact')).not.toBeInTheDocument();
  expect(screen.queryByText('Synthetic Juniper')).not.toBeInTheDocument();
});
test('a mismatched horse response never displays another record as this purpose',async()=>{
  api.get.mockResolvedValue({data:{...data(),horse_id:'unrelated'}});render(detail('requests'));
  expect(await screen.findByRole('alert')).toHaveTextContent('unavailable');
  expect(screen.queryByText('My care question')).not.toBeInTheDocument();
  expect(screen.queryByTestId('owner-request-ask-button')).not.toBeInTheDocument();
});
test('requests returned empty is qualified recent content and still uses the existing explicit request action',async()=>{
  api.get.mockResolvedValue({data:{...data(),recent_owner_requests:[]}});render(detail('requests'));
  expect(await screen.findByText(/No recent care requests were returned/)).toBeInTheDocument();
  expect(screen.getByText(/up to 10 recent/)).toBeInTheDocument();
  expect(screen.getByTestId('owner-request-ask-button')).toHaveTextContent('Ask the barn');
  expect(api.post).not.toHaveBeenCalled();
});
test.each([['parent','parent'],['horse_owner','horse_owner']])('the heading doesn\'t call the horse theirs for %s',async(_,role)=>{
  // A guardian can hold either role (guardianship is the link), so the page says what's true of everyone who reaches it.
  mockActor={id:'someone',role,barn_id:'barn'};
  render(<MemoryRouter initialEntries={['/owner/horses/horse']}><Routes><Route path='/owner/horses/:horseId' element={<OwnerCareLedger/>}/></Routes></MemoryRouter>);
  await screen.findByTestId('owner-care-status');
  expect(screen.getByRole('heading',{level:1})).toHaveTextContent("This horse's care");
});
test('query strings cannot turn the existing care route into a different content purpose',async()=>{
  render(<MemoryRouter initialEntries={['/owner/horses/horse?purpose=health&from=training']}><Routes><Route path='/owner/horses/:horseId' element={<OwnerCareLedger/>}/></Routes></MemoryRouter>);
  await screen.findByTestId('owner-care-status');
  expect(screen.getByRole('heading',{level:1})).toHaveTextContent("This horse's care");
  expect(screen.getByTestId('owner-care-details')).toBeInTheDocument();
  expect(screen.getByRole('link',{name:'Back to Training Notes'})).toHaveAttribute('href','/my-horses/training');
});
test('purpose homes do not guess a route for an unregistered purpose or extra segment',()=>{
  expect(featureHomeForPath('/my-horses/health/horse/extra')).toBeNull();
  expect(featureHomeForPath('/my-horses/unregistered/horse')).toBeNull();
});
test('a literal encoded horse identifier is preserved for the existing read endpoint',async()=>{
  const id='owned horse/?%雪';api.get.mockResolvedValue({data:{...data(),horse_id:id}});
  render(<MemoryRouter initialEntries={[`/my-horses/training/${encodeURIComponent(id)}`]}><Routes><Route path='/my-horses/training/:horseId' element={<OwnerCareLedger purpose='training'/>}/></Routes></MemoryRouter>);
  await screen.findByText(/Shared transitions/);
  expect(api.get).toHaveBeenCalledWith(`/horse-ledger/${encodeURIComponent(id)}/owner-summary`,expect.objectContaining({_expectedUser:'owner',_expectedBarn:'barn'}));
});

test('a different purpose on the same mounted horse starts a new scoped read and hides the old purpose',async()=>{
  const view=render(detail('training'));await screen.findByText(/Shared transitions/);
  api.get.mockImplementation(()=>new Promise(()=>{}));
  view.rerender(detail('health'));
  expect(screen.queryByText(/Shared transitions/)).not.toBeInTheDocument();
  expect(screen.getByTestId('owner-care-loading')).toBeInTheDocument();
});
test('changing the selected horse hides previous health data until the new horse is confirmed',async()=>{
  // The real routed case remounts the subject-keyed body when params change.
  // Use a navigator here so the actual useParams subject changes.
  function Choose(){const navigate=useNavigate();return <><button onClick={()=>navigate('/my-horses/health/other')}>Select another horse</button><Routes><Route path='/my-horses/health/:horseId' element={<OwnerCareLedger purpose='health'/>}/></Routes></>;}
  render(<MemoryRouter initialEntries={['/my-horses/health/horse']}><Choose/></MemoryRouter>);await screen.findByText('Recorded health fact');
  api.get.mockImplementation(()=>new Promise(()=>{}));fireEvent.click(screen.getByRole('button',{name:'Select another horse'}));
  expect(screen.queryByText('Recorded health fact')).not.toBeInTheDocument();
  expect(screen.getByTestId('owner-care-loading')).toBeInTheDocument();
  // The newest care read is the new horse's (other reads, such as its correction requests, may follow it).
  const summaries=api.get.mock.calls.filter(([url])=>String(url).endsWith('/owner-summary'));
  expect(summaries[summaries.length-1]).toEqual(['/horse-ledger/other/owner-summary',expect.objectContaining({_expectedUser:'owner',_expectedBarn:'barn'})]);
});
