import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import TrainerBillingAgreements, {restoreAgreementPrice} from './TrainerBillingAgreements';
import { api } from '../lib/api';
import { sealRecovery } from '../lib/recoveryLifecycle';
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
let mockUser = { id: 'trainer', barn_id: 'barn', role: 'trainer', minor_status: 'adult' };
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
const mockPreserve = jest.fn(async () => true), mockComplete = jest.fn(async () => true);
let mockOptions;
jest.mock('../hooks/useProtectedDraft', () => ({ __esModule: true, default: (options) => { mockOptions = options; return { status: 'ready', ready: true, preserve: mockPreserve, complete: mockComplete }; } }));
const workspace = { programs: [], agreements: [], payers: [{ id: 'payer', full_name: 'Adult rider' }], beneficiaries: [{ kind: 'rider', id: 'rider', name: 'No horse rider' }], can_review: true };
const saved = { request_id: 'binding-request-001', program_id: '', program_name: 'Trainer program', agreement_id: '', payer_user_id: 'payer', subject: 'rider:rider', source_reference: 'source-123', source_version: '1', reviewed_terms: 'Two private lessons each week for the named rider.', price_cents: '30000', currency: 'USD', cadence: 'monthly', allowance_count: '2', allowance_unit: 'private lessons', allowance_period: 'weekly', effective_from: '2026-10-14', effective_through: '' };
const page = () => <MemoryRouter initialEntries={['/billing/trainer-agreements']}><TrainerBillingAgreements /></MemoryRouter>;
const restore = (value = { form: saved, pendingCreate: null }) => act(() => mockOptions.onRestore(value));
beforeEach(() => { jest.clearAllMocks(); mockUser = { id: 'trainer', barn_id: 'barn', role: 'trainer', minor_status: 'adult' }; mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true); api.get.mockImplementation(async () => ({ data: workspace })); });

test.each([['trainer', '/dashboard/trainer'], ['rider', '/dashboard/rider']])('%s title and return paths require no facility invoice access', async (role, dashboard) => {
  mockUser = { ...mockUser, role };
  render(page());
  expect(screen.getByTestId('feature-home-title')).toHaveAttribute('href', '/billing/trainer-agreements');
  expect(screen.getByRole('link', { name: 'Back to Home' })).toHaveAttribute('href', dashboard);
  await screen.findByText('Recorded Agreements');
});

test('restored review keeps exact raw input but never approval or submission', async () => {
  render(page()); await screen.findByText('Record Reviewed Agreement'); restore();
  expect(screen.getByLabelText('Trainer service amount')).toHaveValue('300.00');
  expect(screen.getByLabelText(/I reviewed the source/)).not.toBeChecked();
  expect(api.post).not.toHaveBeenCalled();
  expect(mockOptions.value.form).toEqual(restoreAgreementPrice(saved));
  act(() => mockOptions.onLock());
  expect(screen.queryByLabelText('Reviewed terms')).not.toBeInTheDocument();
});

test.each([
  ['by_week', undefined], ['by_day', undefined], ['full', undefined], ['custom', 0], ['custom', 8],
])('trainer proposes a monthly allowance using %s with custom count %s', async (method, custom) => {
  api.post.mockResolvedValue({ data: { state: 'complete' } });
  render(page());
  await screen.findByText('Record Reviewed Agreement');
  const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
  fill('Program name', 'Winter program');
  fill('Adult payer', 'payer');
  fill('Services for', 'rider:rider');
  fill('Source agreement reference', 'winter-001');
  fill('Source version', '1');
  fill('Trainer service amount', '300');
  fill('Allowance period', 'monthly');
  fill('Included allowance count', '8');
  fill('Reviewed terms', 'Eight lessons per month for the named rider.');
  expect(screen.getByLabelText('Partial-period method')).toHaveValue('by_day');
  fill('Partial-period method', method);
  if (custom !== undefined) fill('Partial-period count (lessons)', String(custom));
  fireEvent.click(screen.getByLabelText(/I reviewed the source/));
  fireEvent.click(screen.getByText('Record for adult review'));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const [route, proposal, context] = api.post.mock.calls[0];
  expect(route).toBe('/billing/trainer-bindings');
  expect(context).toMatchObject({ _expectedUser: 'trainer', _expectedBarn: 'barn' });
  expect(proposal).toMatchObject({ allowance_period: 'monthly', allowance_unit: 'lessons', allowance_count: 8 });
  expect(proposal.proration_method ?? 'by_day').toBe(method);
  if (custom === undefined) expect(proposal).not.toHaveProperty('custom_count');
  else expect(proposal.custom_count).toBe(custom);
});

test('restoring a custom horse-session count requires confirmation and excludes it from a full proposal', async () => {
  const form = { ...saved, allowance_period: 'monthly', allowance_unit: 'training sessions',
    proration_method: 'custom', custom_count: '1', subject: 'horse:horse' };
  api.get.mockResolvedValue({ data: { ...workspace, beneficiaries: [{ kind: 'horse', id: 'horse', name: 'Horse' }] } });
  api.post.mockResolvedValue({ data: { state: 'complete' } });
  render(page()); await screen.findByText('Record Reviewed Agreement');
  restore({ form, pendingCreate: null });
  expect(screen.getByLabelText('Partial-period count (training sessions)')).toHaveValue(1);
  expect(screen.getByLabelText(/I reviewed the source/)).not.toBeChecked();
  fireEvent.change(screen.getByLabelText('Partial-period method'), { target: { value: 'full' } });
  fireEvent.click(screen.getByLabelText(/I reviewed the source/));
  fireEvent.click(screen.getByText('Record for adult review'));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const proposal = api.post.mock.calls[0][1];
  expect(proposal).toMatchObject({ proration_method: 'full', allowance_unit: 'training sessions' });
  expect(proposal).not.toHaveProperty('custom_count');
});

test('changing the allowance period drops a method the new period cannot use', async () => {
  render(page()); await screen.findByText('Record Reviewed Agreement'); restore();
  const method = screen.getByLabelText('Partial-period method');
  fireEvent.change(method, { target: { value: 'by_week' } });
  fireEvent.change(screen.getByLabelText('Allowance period'), { target: { value: 'contract_term' } });
  expect(method).toHaveValue('by_day');
  expect(method.querySelector('option[value="by_week"]')).toBeNull();
  fireEvent.change(method, { target: { value: 'full' } });
  fireEvent.change(screen.getByLabelText('Allowance period'), { target: { value: 'not_included' } });
  expect(screen.queryByLabelText('Partial-period method')).toBeNull();
  expect(mockOptions.value.form).not.toHaveProperty('proration_method');
});

test('an out-of-range custom count cannot be proposed through draft submission', async () => {
  render(page()); await screen.findByText('Record Reviewed Agreement'); restore();
  fireEvent.change(screen.getByLabelText('Partial-period method'), { target: { value: 'custom' } });
  fireEvent.change(screen.getByLabelText('Partial-period count (private lessons)'), { target: { value: '3' } });
  fireEvent.click(screen.getByLabelText(/I reviewed the source/));
  await act(async () => { expect(await mockOptions.onSubmit()).toBe(false); });
  expect(screen.getByRole('alert')).toHaveTextContent('from zero to the included allowance count');
  expect(api.post).not.toHaveBeenCalled();
});

test('storage failure prevents official proposal and keeps editable text', async () => {
  mockPreserve.mockRejectedValue(new Error('Storage failed'));
  render(page()); await screen.findByText('Record Reviewed Agreement'); restore();
  fireEvent.click(screen.getByLabelText(/I reviewed the source/));
  fireEvent.click(screen.getByText('Record for adult review'));
  await screen.findByText('Private preservation failed. Nothing was recorded.');
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByLabelText('Reviewed terms')).toHaveValue(saved.reviewed_terms);
  expect(screen.getByLabelText('Reviewed terms')).toBeEnabled();
});

test('lost proposal response keeps command and checks receipt without a second POST', async () => {
  api.post.mockRejectedValue(new Error('Lost reply'));
  render(page()); await screen.findByText('Record Reviewed Agreement'); restore();
  fireEvent.click(screen.getByLabelText(/I reviewed the source/));
  fireEvent.click(screen.getByText('Record for adult review'));
  await screen.findByText(/The result is unknown/);
  expect(screen.getByLabelText('Reviewed terms')).toBeDisabled();
  expect(mockPreserve).toHaveBeenCalledWith({ form: restoreAgreementPrice(saved), pendingCreate: { request_id: saved.request_id } });
  api.get.mockImplementation(async (url) => ({ data: url.includes('/receipts/') ? { state: 'complete' } : workspace }));
  fireEvent.click(screen.getByText('Check saved agreement request'));
  await waitFor(() => expect(mockComplete).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledWith('/billing/trainer-bindings/receipts/binding-request-001', expect.objectContaining({ _expectedUser: 'trainer', _expectedBarn: 'barn' }));
});

test('a restored unknown command remains held on missing receipt', async () => {
  render(page()); await screen.findByText('Record Reviewed Agreement'); restore({ form: restoreAgreementPrice(saved), pendingCreate: { request_id: saved.request_id } });
  api.get.mockRejectedValue({ response: { status: 404 } });
  fireEvent.click(screen.getByText('Check saved agreement request'));
  await screen.findByText(/The result is unknown/);
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByLabelText('Reviewed terms')).toBeDisabled();
});

test.each(['lock', 'account'])('a deferred proposal cannot repopulate or complete after %s change', async (kind) => {
  let done;
  api.post.mockReturnValue(new Promise((resolve) => { done = resolve; }));
  const view = render(page()); await screen.findByText('Record Reviewed Agreement'); restore();
  fireEvent.click(screen.getByLabelText(/I reviewed the source/)); fireEvent.click(screen.getByText('Record for adult review'));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  if (kind === 'lock') act(() => mockOptions.onLock());
  else { mockUser = { ...mockUser, id: 'othertrainer' }; view.rerender(page()); }
  await act(async () => done({ data: { state: 'complete' } }));
  expect(mockComplete).not.toHaveBeenCalled();
  expect(screen.queryByDisplayValue(saved.reviewed_terms)).not.toBeInTheDocument();
});

test('payer reviews exact price/allowance/source and explicitly accepts without payment', async () => {
  mockUser = { id: 'payer', barn_id: 'barn', role: 'rider', minor_status: 'adult' };
  api.get.mockResolvedValue({ data: { ...workspace, can_review: false, agreements: [{ id: 'agreement', status: 'active', program_name: 'Trainer program', versions: [{ version: 1, status: 'pending', payer_user_id: 'payer', source_reference: 'source-123', source_version: 'v1', price_cents: 30000, pricing_disclosure:{hash:'quote-hash',quote:{buyer_price_cents:32100}}, currency: 'USD', cadence: 'monthly', allowance_count: 2, allowance_unit: 'lessons', allowance_period: 'weekly', proration_method: 'custom', custom_count: 0, effective_from: '2026-10-14', reviewed_terms: saved.reviewed_terms }] }] } });
  api.post.mockResolvedValue({ data: { status: 'accepted' } });
  render(page()); await screen.findByText('Agreement source-123 (v1)');
  expect(screen.getByText('Each partial period includes 0 lessons.')).toBeInTheDocument();
  expect(screen.getByText(/Service amount 300\.00 USD per monthly/)).toBeInTheDocument();
  expect(screen.getByText(/including the platform service fee: \$321.00 per monthly/)).toBeInTheDocument();
  expect(screen.getByText('Accept responsibility')).toBeDisabled();
  fireEvent.click(screen.getByLabelText(/I reviewed this exact version/)); fireEvent.click(screen.getByText('Accept responsibility'));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith('/billing/trainer-bindings/agreements/agreement/respond', { version: 1, accept: true, confirmed: true }, expect.objectContaining({ _expectedUser: 'payer', _expectedBarn: 'barn' })));
  expect(api.post.mock.calls).toHaveLength(1);
  expect(mockPreserve).not.toHaveBeenCalled();
});

test.each([
  [{}, 'Partial periods are counted by day, rounded up.'],
  [{ version: 2, proration_method: 'custom', custom_count: 3 },
    'If this version starts during an existing monthly allowance, that allowance keeps its starting terms until it ends.'],
  [{ allowance_period: 'contract_term', proration_method: 'custom', custom_count: 3 },
    'This open-ended term keeps its full allowance even if a later version ends it early.'],
])('the payer sees the effective part-period rule for %o', async (terms, explanation) => {
  mockUser = { id: 'payer', barn_id: 'barn', role: 'rider', minor_status: 'adult' };
  const version = { ...saved, version: 1, status: 'pending', payer_user_id: 'payer',
    allowance_period: 'monthly', allowance_count: 8, ...terms };
  api.get.mockResolvedValue({ data: { ...workspace, can_review: false, agreements: [
    { id: 'agreement', status: 'active', program_name: 'Trainer program', versions: [version] },
  ] } });
  render(page());
  expect(await screen.findByText(explanation)).toBeInTheDocument();
});

test.each([
  ['horse', 'training sessions'],
  ['rider', 'lessons'],
])('the payer sees the monthly by-week rule for a %s allowance', async (kind, unit) => {
  mockUser = { id: 'payer', barn_id: 'barn', role: 'rider', minor_status: 'adult' };
  const version = { ...saved, version: 1, status: 'pending', payer_user_id: 'payer',
    beneficiary: { kind, id: 'participant' }, allowance_period: 'monthly', allowance_count: 8,
    allowance_unit: unit, proration_method: 'by_week', reviewed_terms: `Eight ${unit} per month.` };
  api.get.mockResolvedValue({ data: { ...workspace, can_review: false, agreements: [
    { id: 'agreement', status: 'active', program_name: 'Trainer program', versions: [version] },
  ] } });
  render(page());
  expect(await screen.findByText(`8 ${unit} (monthly)`, { exact: false })).toBeInTheDocument();
  expect(screen.getByText('Each Monday–Sunday week in a partial month counts for one quarter of the monthly allowance. The total rounds up to a whole number, up to the monthly allowance.')).toBeInTheDocument();
});

test.each([
  [2, 'half'],
  [1, 'quarter'],
])('the payer sees the accepted %s-quarter group lesson rate', async (quarters, fraction) => {
  mockUser = { id: 'payer', barn_id: 'barn', role: 'rider', minor_status: 'adult' };
  const version = { ...saved, version: 1, status: 'accepted', payer_user_id: 'payer',
    beneficiary: { kind: 'rider', id: 'rider' }, allowance_period: 'monthly', allowance_count: 8,
    allowance_unit: 'lesson units', group_lesson_quarters: quarters, reviewed_terms: 'Eight lesson units per month.',
    source_hash: 'accepted-terms', accepted_source_hash: 'accepted-terms', accepted_by: 'payer' };
  api.get.mockResolvedValue({ data: { ...workspace, can_review: false, agreements: [
    { id: 'agreement', status: 'active', program_name: 'Trainer program', versions: [version] },
  ] } });
  render(page());
  expect(await screen.findByText('8 lesson units (monthly)', { exact: false })).toBeInTheDocument();
  expect(screen.getByText(`Each covered group lesson uses one ${fraction} of a lesson unit.`)).toBeInTheDocument();
});

test('the payer sees no accepted group rate on a historical private-only agreement or pending amendment', async () => {
  mockUser = { id: 'payer', barn_id: 'barn', role: 'rider', minor_status: 'adult' };
  const historical = { ...saved, version: 1, status: 'accepted', payer_user_id: 'payer',
    allowance_count: 8, allowance_period: 'monthly', allowance_unit: 'lesson units',
    source_hash: 'accepted-terms', accepted_source_hash: 'accepted-terms', accepted_by: 'payer',
    reviewed_terms: 'Eight lesson units per month.' };
  const pending = { ...historical, version: 2, status: 'pending', allowance_count: 6,
    group_lesson_quarters: 1, source_hash: 'proposed-terms', accepted_source_hash: undefined, accepted_by: undefined,
    reviewed_terms: 'Six lesson units per month.' };
  api.get.mockResolvedValue({ data: { ...workspace, can_review: false, agreements: [
    { id: 'agreement', status: 'active', program_name: 'Trainer program', versions: [historical, pending] },
  ] } });
  render(page());
  expect(await screen.findByText('8 lesson units (monthly)', { exact: false })).toBeInTheDocument();
  expect(screen.getByText('6 lesson units (monthly)', { exact: false })).toBeInTheDocument();
  expect(screen.queryByText(/Each covered group lesson uses/)).not.toBeInTheDocument();
});

test.each([
  ['missing source hash', { source_hash: undefined }],
  ['missing acceptance hash', { accepted_source_hash: undefined }],
  ['conflicting acceptance hash', { accepted_source_hash: 'different-terms' }],
  ['different accepter', { accepted_by: 'another-adult' }],
  ['unsupported beneficiary', { beneficiary: { kind: 'horse', id: 'horse' } }],
])('unverified group rate stays hidden for %s while a verified sibling remains readable', async (_reason, changes) => {
  mockUser = { id: 'payer', barn_id: 'barn', role: 'rider', minor_status: 'adult' };
  const verified = { ...saved, version: 1, status: 'accepted', payer_user_id: 'payer',
    beneficiary: { kind: 'student', id: 'student' }, allowance_count: 8, allowance_period: 'monthly',
    allowance_unit: 'lesson units', group_lesson_quarters: 1, source_hash: 'accepted-terms',
    accepted_source_hash: 'accepted-terms', accepted_by: 'payer' };
  const unverified = { ...verified, version: 2, group_lesson_quarters: 2,
    reviewed_terms: 'The second version keeps its regular terms readable.', ...changes };
  api.get.mockResolvedValue({ data: { ...workspace, can_review: false, agreements: [
    { id: 'agreement', status: 'active', program_name: 'Trainer program', versions: [verified, unverified] },
  ] } });
  render(page());
  expect(await screen.findByText(unverified.reviewed_terms)).toBeInTheDocument();
  expect(screen.getByText('Each covered group lesson uses one quarter of a lesson unit.')).toBeInTheDocument();
  expect(screen.queryByText('Each covered group lesson uses one half of a lesson unit.')).not.toBeInTheDocument();
});

test('minor account has no agreement fetch or authoring surface', () => {
  mockUser = { ...mockUser, minor_status: 'minor_13_to_17' };
  render(page()); expect(screen.getByText('Billing is not available on this account.')).toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});


test('HTTP 200 processing stays held and never clears the journal', async () => {
  api.post.mockResolvedValue({ data: { state: 'processing' } });
  render(page()); await screen.findByText('Record Reviewed Agreement'); restore();
  fireEvent.click(screen.getByLabelText(/I reviewed the source/)); fireEvent.click(screen.getByText('Record for adult review'));
  await screen.findByText(/The request is still unresolved/);
  expect(mockComplete).not.toHaveBeenCalled();
  expect(screen.getByLabelText('Reviewed terms')).toBeDisabled();
});

test('payer lock clears displayed terms and blocks delayed reload data', async () => {
  mockUser = { id: 'payer', barn_id: 'barn', role: 'rider', minor_status: 'adult' };
  let done;
  api.get.mockReturnValue(new Promise((resolve) => { done = resolve; }));
  render(page());
  await act(async () => { await sealRecovery(); });
  await act(async () => done({ data: workspace }));
  expect(screen.getByText(/Protected agreement details are locked/)).toBeInTheDocument();
  expect(screen.queryByText('Recorded Agreements')).not.toBeInTheDocument();
});


test('StrictMode effect remount preserves a usable current editor', async () => {
  api.post.mockResolvedValue({ data: { state: 'complete' } });
  render(<React.StrictMode>{page()}</React.StrictMode>);
  await screen.findByText('Record Reviewed Agreement'); restore();
  fireEvent.click(screen.getByLabelText(/I reviewed the source/));
  fireEvent.click(screen.getByText('Record for adult review'));
  await waitFor(() => expect(mockComplete).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
});


test('currency authoring preserves incomplete raw text and converts only a valid submitted amount',async()=>{
 render(page());await screen.findByText('Record Reviewed Agreement');restore();
 fireEvent.change(screen.getByLabelText('Trainer service amount'),{target:{value:'300..'}});fireEvent.click(screen.getByLabelText(/I reviewed the source/));fireEvent.click(screen.getByText('Record for adult review'));
 expect(api.post).not.toHaveBeenCalled();expect(screen.getByLabelText('Trainer service amount')).toHaveValue('300..');
 fireEvent.change(screen.getByLabelText('Trainer service amount'),{target:{value:'300.25'}});fireEvent.click(screen.getByLabelText(/I reviewed the source/));api.post.mockResolvedValue({data:{state:'complete'}});fireEvent.click(screen.getByText('Record for adult review'));
 await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/billing/trainer-bindings',expect.objectContaining({price_cents:30025}),expect.any(Object)));
 expect(api.post.mock.calls[0][1]).not.toHaveProperty('price_amount');expect(api.post.mock.calls[0][1]).not.toHaveProperty('price_input_version');
});

// G-044: the agreed service amount prints its cents, in the agreement's own currency.
test('the service amount prints its cents, with thousands grouped', async () => {
  mockUser = { id: 'payer', barn_id: 'barn', role: 'rider', minor_status: 'adult' };
  api.get.mockResolvedValue({ data: { ...workspace, can_review: false, agreements: [{ id: 'agreement', status: 'active', program_name: 'Trainer program', versions: [{ version: 1, status: 'pending', payer_user_id: 'payer', source_reference: 'source-123', source_version: 'v1', price_cents: 123450, pricing_disclosure:{hash:'quote-hash',quote:{buyer_price_cents:32100}}, currency: 'USD', cadence: 'monthly', allowance_count: 2, allowance_unit: 'lessons', allowance_period: 'weekly', proration_method: 'custom', custom_count: 0, effective_from: '2026-10-14', reviewed_terms: saved.reviewed_terms }] }] } });
  render(page()); await screen.findByText('Agreement source-123 (v1)');
  expect(screen.getByText(/Service amount 1,234\.50 USD per monthly/)).toBeInTheDocument();
});
