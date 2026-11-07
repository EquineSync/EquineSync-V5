import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
let mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => mockActor.barn_id } }));
jest.mock("../components/LeaseeGrantsPanel", () => () => null);
jest.mock("../components/HorseLedgerAccessPanel", () => () => null);
jest.mock("../components/HorseDocumentsSection", () => () => null);
jest.mock("../components/EmergencyVetAuthorizationCard", () => () => null);
jest.mock("../components/StallRestPanel", () => () => null);
jest.mock("../components/CarePlanChangesPanel", () => () => null);
jest.mock("../components/ProviderDocumentsList", () => () => null);
jest.mock("../components/TrustWorkflowPanel", () => () => null);
jest.mock("../components/OwnerWellbeingPanel", () => () => null);
jest.mock("../components/CompactBillingCard", () => () => null);
import OwnerCareLedger from "./OwnerCareLedger";
import OwnerHorses from "./OwnerHorses";
import PersonalDashboard from "../features/dashboards/PersonalDashboard";
import { OWNER_NAVIGATION, INDIVIDUAL_OWNER_NAVIGATION } from "../lib/roleNavigation";
import { api } from "../lib/api";

const fixture = () => ({ horse_id: "Juniper", care_status: "all_clear", summary_cards: [{ key: "feeding", label: "Feeding", message: "Synthetic Juniper record" }],
  visible_sections: { identity: { name: "Juniper", breed: "Warmblood" }, feeding: { structured: { grain_feed_type: "Synthetic feed", amount_value: 2, amount_unit: "flakes", schedule: [{time:"07:00",label:"Morning",amount:"2 flakes"},{time:"18:00",label:"Evening",amount:"3 flakes"}], internal_notes: "PRIVATE INTERNAL MARKER" } },
    turnout: { structured: { pasture_paddock_assignment: "Pasture A", turnout_group: "Red", required_apparel: ["Assigned blanket"] } } },
  recent_owner_requests: [], training_summary: {} });
function SwitchHorse() { const navigate = useNavigate(); return <button onClick={() => navigate('/owner/horses/Aster')}>Switch fixture horse</button>; }
const show = () => render(<MemoryRouter initialEntries={['/owner/horses/Juniper']}><SwitchHorse /><Routes><Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);
beforeEach(() => { jest.clearAllMocks(); mockActor = { id: "alex", role: "horse_owner", barn_id: "barn-a", workspace: "barn" }; api.get.mockResolvedValue({ data: fixture() }); });

test("owner care navigation reaches the horse roster rather than static dashboard labels", () => {
  for (const nav of [OWNER_NAVIGATION, INDIVIDUAL_OWNER_NAVIGATION]) {
    const items = nav.flatMap(group => group.items);
    expect(items.find(item => /^My Horse/.test(item.label)).to).toBe('/my-horses');
    expect(items.find(item => item.label === 'Daily Care').to).toBe('/my-horses/care');
  }
  render(<MemoryRouter><PersonalDashboard profile="owner" /></MemoryRouter>);
  expect(screen.getByRole('link', { name: /View my horses/i })).toHaveAttribute('href', '/my-horses');
});

test("the current authorized care plan is rendered without staff editing or internal payloads", async () => {
  show(); await screen.findByText('Synthetic feed');
  expect(screen.getByText('Pasture A')).toBeInTheDocument();
  expect(screen.getByText('07:00')).toBeInTheDocument();
  expect(screen.getByText('18:00')).toBeInTheDocument();
  expect(screen.queryByText('PRIVATE INTERNAL MARKER')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /^Edit/ })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("the no-follow-up state is a record overview, not assurance that care was performed", async () => {
  show(); await screen.findByText('Synthetic feed');
  expect(screen.getByTestId('owner-care-status')).toHaveTextContent('Care overview');
  expect(screen.getByTestId('owner-care-status')).toHaveTextContent('Review current instructions and recorded care activity below.');
  expect(screen.queryByText('All clear', {exact:true})).not.toBeInTheDocument();
  expect(screen.queryByText(/care is on track today/i)).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ['barn_reviewing', 'Barn team reviewing', 'The barn team is reviewing care for this horse.'],
  ['follow_up_available', 'Follow-up in progress', 'A follow-up is with the barn team.'],
])('the existing %s state retains its scoped follow-up meaning', async (care_status, label, message) => {
  api.get.mockResolvedValue({data:{...fixture(),care_status}});
  show(); await screen.findByTestId('owner-care-status');
  expect(screen.getByTestId('owner-care-status')).toHaveTextContent(label);
  expect(screen.getByTestId('owner-care-status')).toHaveTextContent(message);
  expect(api.post).not.toHaveBeenCalled();
});

test("C103: a minor owner reads the horse and is offered neither owner action", async () => {
  api.get.mockResolvedValue({ data: { ...fixture(), owner_writes_closed: true } });
  show(); await screen.findByText('Synthetic feed');
  expect(screen.queryByTestId('owner-request-ask-button')).not.toBeInTheDocument();
  expect(screen.queryByTestId('horse-passport-transfer-start')).not.toBeInTheDocument();
  expect(screen.getByTestId('horse-passport-transfer-pending-link')).toBeInTheDocument();
});

test("someone on an owner record asks the barn and isn't offered a transfer they can't start", async () => {
  api.get.mockResolvedValue({ data: { ...fixture(), transfer_closed: true } });
  show(); await screen.findByText('Synthetic feed');
  expect(screen.getByTestId('owner-request-ask-button')).toBeInTheDocument();
  expect(screen.queryByTestId('horse-passport-transfer-start')).not.toBeInTheDocument();
  expect(screen.getByTestId('horse-passport-transfer-pending-link')).toBeInTheDocument();
});

test("an adult owner keeps both", async () => {
  api.get.mockResolvedValue({ data: fixture() });
  show(); await screen.findByText('Synthetic feed');
  expect(screen.getByTestId('owner-request-ask-button')).toBeInTheDocument();
  expect(screen.getByTestId('horse-passport-transfer-start')).toBeInTheDocument();
});

test("unknown care status remains unavailable", async () => {
  api.get.mockResolvedValue({ data: { ...fixture(), care_status: 'unrecognized' } });
  show(); await screen.findByTestId('owner-care-status');
  expect(screen.queryByText('All clear', {exact:true})).not.toBeInTheDocument();
  expect(screen.getByTestId('owner-care-status')).toHaveTextContent('Status unavailable');
  expect(screen.queryByText('Care overview', {exact:true})).not.toBeInTheDocument();
});

test("switching horse hides the previous record before the next read resolves", async () => {
  show(); await screen.findByText('Synthetic Juniper record');
  let complete;
  api.get.mockImplementation(() => new Promise(resolve => { complete = resolve; }));
  fireEvent.click(screen.getByText('Switch fixture horse'));
  expect(screen.queryByText('Synthetic Juniper record')).not.toBeInTheDocument();
  await act(async () => complete({ data: { ...fixture(), horse_id:'Aster', summary_cards:[] } }));
});

test("a current access denial hides care and cannot be replaced by an older successful response", async () => {
  show(); await screen.findByText('Synthetic feed');
  let oldRead;
  api.get.mockImplementationOnce(() => new Promise(resolve => { oldRead = resolve; }));
  fireEvent.click(screen.getByRole('button', {name:'Refresh care'}));
  api.get.mockRejectedValueOnce({ response: {status:404} });
  await act(async () => { window.dispatchEvent(new Event('focus')); });
  expect(await screen.findByRole('alert')).toHaveTextContent('Care is unavailable');
  expect(screen.queryByText('Synthetic feed')).not.toBeInTheDocument();
  await act(async () => oldRead({data:fixture()}));
  expect(screen.getByRole('alert')).toHaveTextContent('Care is unavailable');
  expect(screen.queryByText('All clear', {exact:true})).not.toBeInTheDocument();
});

test("changing account seals the old care view while the new account is checked", async () => {
  const view = show(); await screen.findByText('Synthetic feed');
  api.get.mockImplementation(() => new Promise(() => {}));
  mockActor = {...mockActor,id:'pat',barn_id:'other-barn'};
  view.rerender(<MemoryRouter initialEntries={['/owner/horses/Juniper']}><Routes><Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);
  expect(screen.queryByText('Synthetic feed')).not.toBeInTheDocument();
});

test("a mismatched response is unavailable rather than showing another horse's care", async () => {
  api.get.mockResolvedValue({data:{...fixture(),horse_id:'OtherHorse'}});
  show(); expect(await screen.findByRole('alert')).toHaveTextContent('Care is unavailable');
  expect(screen.queryByText('Synthetic feed')).not.toBeInTheDocument();
});

test("the owner roster opens the exact authorized horse without a guessed ID", async () => {
  api.get.mockResolvedValue({data:{items:[{id:'owned horse',name:'Juniper',breed:'Warmblood'}]}});
  render(<MemoryRouter><OwnerHorses /></MemoryRouter>);
  expect(await screen.findByRole('link',{name:'View care for Juniper'})).toHaveAttribute('href','/owner/horses/owned%20horse');
  expect(api.get).toHaveBeenCalledWith('/owner/horses',expect.objectContaining({_expectedUser:'alex',_expectedBarn:'barn-a'}));
  expect(api.post).not.toHaveBeenCalled();
});

test("an empty roster is distinct from a failed horse-list read", async () => {
  api.get.mockResolvedValue({data:{items:[]}});
  const view=render(<MemoryRouter><OwnerHorses /></MemoryRouter>);
  expect(await screen.findByText(/No horses are linked/)).toBeInTheDocument();
  view.unmount(); api.get.mockRejectedValue(new Error('denied'));
  render(<MemoryRouter><OwnerHorses /></MemoryRouter>);
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded');
  expect(screen.queryByText(/No horses are linked/)).not.toBeInTheDocument();
});

test("an older roster cannot appear in a different account's workspace", async () => {
  let finish;
  api.get.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));
  const view=render(<MemoryRouter><OwnerHorses /></MemoryRouter>);
  mockActor={...mockActor,id:'pat',barn_id:'other-barn'};
  api.get.mockResolvedValue({data:{items:[]}});
  view.rerender(<MemoryRouter><OwnerHorses /></MemoryRouter>);
  await screen.findByText(/No horses are linked/);
  await act(async()=>finish({data:{items:[{id:'secret',name:'Previous owner horse'}]}}));
  expect(screen.queryByText('Previous owner horse')).not.toBeInTheDocument();
});

test("a resumed roster removes prior links after authorization is withdrawn", async () => {
  api.get.mockResolvedValue({data:{items:[{id:'Juniper',name:'Juniper'}]}});
  render(<MemoryRouter><OwnerHorses /></MemoryRouter>);
  await screen.findByRole('link',{name:'View care for Juniper'});
  api.get.mockRejectedValue({response:{status:403}});
  await act(async()=>window.dispatchEvent(new Event('focus')));
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded');
  expect(screen.queryByRole('link',{name:'View care for Juniper'})).not.toBeInTheDocument();
});

test("known zero and false care values remain visible while arbitrary notes stay absent", async () => {
  const data=fixture();
  data.visible_sections.feeding.structured.amount_value=0;
  data.visible_sections.feeding.structured.water_check_required=false;
  data.visible_sections.feeding.structured.staff_only_warnings='STAFF NOTE MARKER';
  data.visible_sections.riding_training={structured:{trainer_notes:'PRIVATE TRAINER NOTE',discipline:'Dressage'}};
  api.get.mockResolvedValue({data});show();
  await screen.findByText('Synthetic feed');
  expect(screen.getByText('0',{exact:true})).toBeInTheDocument();
  expect(screen.getByText('No',{exact:true})).toBeInTheDocument();
  expect(screen.getByText('Dressage')).toBeInTheDocument();
  expect(screen.queryByText('STAFF NOTE MARKER')).not.toBeInTheDocument();
  expect(screen.queryByText('PRIVATE TRAINER NOTE')).not.toBeInTheDocument();
});

test.each(['admin', 'barn_manager'])("%s preview returns to its authorized horse home", async (role) => {
  mockActor = {...mockActor, id:'staff-preview', role};
  show(); await screen.findByText('Synthetic feed');
  expect(screen.getByRole('link', {name:'Back to Horses'})).toHaveAttribute('href', '/horses');
  expect(screen.getByTestId('feature-home-title')).toHaveAttribute('href', '/horses');
  expect(screen.queryByRole('link', {name:'Back to My Horses'})).not.toBeInTheDocument();
});

test.each(['admin', 'barn_manager'])("%s denied preview retains an authorized safe return", async (role) => {
  mockActor = {...mockActor, id:'staff-preview', role};
  api.get.mockRejectedValue({response:{status:404}});
  show(); await screen.findByRole('alert');
  expect(screen.getByRole('link', {name:'Back to Horses'})).toHaveAttribute('href', '/horses');
  expect(screen.queryByRole('link', {name:'Back to My Horses'})).not.toBeInTheDocument();
});

test("a guardian returns to the Owner Portal: /my-horses refuses a parent", async () => {
  mockActor = {...mockActor, id:'pat', role:'parent'};
  render(<MemoryRouter initialEntries={['/owner/horses/Juniper']}><Routes><Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);
  await screen.findByText('Synthetic feed');
  expect(screen.getByRole('link', {name:'Back to Owner Portal'})).toHaveAttribute('href', '/owner-portal');
  expect(screen.queryByRole('link', {name:'Back to My Horses'})).not.toBeInTheDocument();
});

test("owner care context still returns to its own care roster", async () => {
  render(<MemoryRouter initialEntries={['/owner/horses/Juniper?from=care']}><Routes><Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);
  await screen.findByText('Synthetic feed');
  expect(screen.getByRole('link', {name:'Back to My Horses'})).toHaveAttribute('href', '/my-horses/care');
  expect(screen.getByTestId('feature-home-title')).toHaveAttribute('href', '/my-horses/care');
});

test.each([
  ['', '/my-horses', 'Back to My Horses'],
  ['?from=training', '/my-horses/training', 'Back to Training Notes'],
  ['?from=health', '/my-horses/health', 'Back to Health'],
  ['?from=requests', '/my-horses/requests', 'Back to Requests'],
  ['?from=https://unrelated.invalid', '/my-horses', 'Back to My Horses'],
])('full-care title and Back preserve only a known current origin %s', async (query, destination, backLabel) => {
  render(<MemoryRouter initialEntries={[`/owner/horses/Juniper${query}`]}><Routes><Route path="/owner/horses/:horseId" element={<OwnerCareLedger />} /></Routes></MemoryRouter>);
  await screen.findByText('Synthetic feed');
  expect(screen.getByRole('link', {name:backLabel})).toHaveAttribute('href', destination);
  expect(screen.getByTestId('feature-home-title')).toHaveAttribute('href', destination);
  expect(api.post).not.toHaveBeenCalled();
});

test('the Daily Care chooser title stays in the named care home', async () => {
  api.get.mockResolvedValue({data:{items:[]}});
  render(<MemoryRouter initialEntries={['/my-horses/care']}><OwnerHorses care /></MemoryRouter>);
  await screen.findByText(/No horses are linked/);
  expect(screen.getByRole('link',{name:'Daily Care'})).toHaveAttribute('href','/my-horses/care');
  expect(api.post).not.toHaveBeenCalled();
});
