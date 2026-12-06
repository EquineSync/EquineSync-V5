import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom';
import Onboarding from './Onboarding';
import BulkImport from './BulkImport';
import { api } from '../lib/api';
import { InputRecoveryProvider } from '../context/InputRecoveryContext';
import { sealRecovery } from '../lib/recoveryLifecycle';
let mockUser = { id: 'operator', barn_id: 'barn-a', role: 'barn_owner' };
const mockPreserve = jest.fn();
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, activeBarn: { get: () => null }, track: jest.fn() }));
jest.mock('../components/Logo', () => ({ Logo: () => null }));
jest.mock('../components/onboarding/SetupCompletePanel', () => () => null);
jest.mock('../components/onboarding/ReviewStep', () => () => <div>Saved review</div>);
jest.mock('../components/onboarding/StaffStep', () => () => <div>Staff editor</div>);
jest.mock('../components/onboarding/OperationsSetupStep', () => () => <div>Operations editor</div>);
jest.mock('../components/onboarding/BarnStep', () => props => <MockDraft {...props} kind="barn" />);
jest.mock('../components/onboarding/CrudStep', () => props => <MockDraft {...props} />);
jest.mock('../components/onboarding/RecordsStep', () => ({ OwnersStep: props => <MockDraft {...props} kind="owners" />, HorsesStep: props => <MockDraft {...props} kind="horses" />, RidersStep: props => <MockDraft {...props} kind="riders" />, CsvImportPanel: props => <><MockDraft kind={props.kind} /><button onClick={() => props.onImported?.({ created: 1, skipped: 0, held: 1, errors: 2 })}>Report partial result</button></> }));
function MockDraft({ kind, onAnyChange }) {
  const { useInputRecovery } = require('../context/InputRecoveryContext');
  const context = useInputRecovery(), dirty = React.useRef(false);
  const [value, setValue] = React.useState('');
  React.useEffect(() => context.register(kind, { label: kind, dirty: () => dirty.current, flush: async () => { await mockPreserve(); dirty.current = false; }, discard: async () => { dirty.current = false; setValue(''); }, submit: async () => false }), [context, kind]);
  return <input aria-label={`${kind} raw`} value={value} onChange={e => { dirty.current = true; setValue(e.target.value); onAnyChange?.(); }} />;
}
const steps = ['barn','locations','owners','horses','riders','feed_templates','inventory','operations_setup','staff','schedules','review'].map(id => ({ id, label: id, required: ['barn','locations','owners','horses','feed_templates','review'].includes(id) }));
let progress;
const readiness = { can_finalize: true, can_complete: false, blockers: [{ step_id: 'barn' }], required_steps: steps.filter(x => x.required).map(x => ({ ...x, status: 'blocked' })), optional_steps: [] };
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
beforeEach(() => {
  jest.clearAllMocks(); mockUser = { id: 'operator', barn_id: 'barn-a', role: 'barn_owner' }; mockPreserve.mockResolvedValue(undefined);
  progress = { steps: {}, current_step: 'barn', completed: false };
  api.get.mockImplementation(async path => ({ data: path === '/onboarding/steps' ? { steps } : path === '/onboarding/progress' ? progress : path === '/onboarding/readiness' ? readiness : { kinds: ['owners','inventory','recurring_schedules'].map(kind => ({ kind, label: kind, status: 'active', columns: ['name'] })) } }));
  api.patch.mockImplementation(async (_, body) => { progress = { ...progress, steps: { ...progress.steps, ...(body.step_id ? { [body.step_id]: body.status } : {}) }, current_step: body.current_step || progress.current_step }; return { data: progress }; });
});
const view = (Page, path) => <MemoryRouter initialEntries={[path]}><InputRecoveryProvider><Page /></InputRecoveryProvider></MemoryRouter>;
test('normal setup exposes migration without requesting AI or changing readiness', async () => {
  render(view(Onboarding, '/setup/facility')); await screen.findByLabelText('barn raw');
  expect(screen.getByRole('heading', { name: 'Migrate your existing records with AI' })).toBeInTheDocument();
  // FF-05-R005: the migration guide asks once whether inbox search can be offered. That read is not an AI request.
  expect(api.get.mock.calls.map(([path]) => path).filter(path => !path.startsWith('/onboarding/'))).toEqual(['/inbox/gmail/capabilities']);
  await userEvent.click(screen.getByText('Open private workflows'));
  await screen.findByText('New workflow'); expect(api.get).toHaveBeenCalledWith('/ai/workflows');
  expect(api.post).not.toHaveBeenCalled(); expect(api.patch).not.toHaveBeenCalled();
  expect(progress.completed).toBe(false);
});
test('wizard navigation retains private work with no domain submission', async () => {
  render(view(Onboarding, '/setup/facility')); await userEvent.type(await screen.findByLabelText('barn raw'), 'Unfinished barn');
  await userEvent.click(screen.getByTestId('step-nav-locations')); await screen.findByRole('alertdialog'); expect(screen.queryByLabelText('locations raw')).toBeNull();
  await userEvent.click(screen.getByRole('button', { name: 'Stay' })); expect(screen.getByLabelText('barn raw')).toHaveValue('Unfinished barn');
  await userEvent.click(screen.getByTestId('step-nav-locations')); await userEvent.click(screen.getByRole('button', { name: 'Save draft' }));
  await screen.findByLabelText('locations raw'); expect(mockPreserve).toHaveBeenCalledTimes(1); expect(api.post).not.toHaveBeenCalled();
});
// FF-05-R005 (R005-B): the guide's link to Bulk Import is router navigation, so leaving Setup with unsaved input asks first.
test('the guide link to Bulk Import leaves Setup only through the unsaved-input question', async () => {
  function Where() { const location = useLocation(); return <p data-testid="where">{location.pathname}</p>; }
  render(<MemoryRouter initialEntries={['/setup/facility']}><InputRecoveryProvider><Onboarding /><Where /></InputRecoveryProvider></MemoryRouter>);
  await userEvent.type(await screen.findByLabelText('barn raw'), 'Unfinished barn');
  await waitFor(() => expect(api.patch).toHaveBeenCalled());                   // typing marks the barn step in progress (Setup's own behaviour)
  const progressWrites = api.patch.mock.calls.length;
  await userEvent.click(screen.getByRole('link', { name: 'Open bulk import' })); await screen.findByRole('alertdialog');
  expect(screen.getByTestId('where')).toHaveTextContent(/^\/setup\/facility$/);
  await userEvent.click(screen.getByRole('button', { name: 'Stay' }));
  expect(screen.getByLabelText('barn raw')).toHaveValue('Unfinished barn'); expect(screen.getByTestId('where')).toHaveTextContent(/^\/setup\/facility$/);
  await userEvent.click(screen.getByRole('link', { name: 'Open bulk import' })); await userEvent.click(screen.getByRole('button', { name: 'Save draft' }));
  await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent(/^\/settings\/import$/));
  expect(mockPreserve).toHaveBeenCalledTimes(1); expect(api.post).not.toHaveBeenCalled();
  expect(api.patch).toHaveBeenCalledTimes(progressWrites);                     // the link itself writes nothing
});
test('same generic component remounts across kinds after guarded leave', async () => {
  render(view(Onboarding, '/setup/facility?step=locations')); await userEvent.type(await screen.findByLabelText('locations raw'), 'Pasture A');
  await userEvent.click(screen.getByTestId('step-nav-inventory')); await userEvent.click(screen.getByRole('button', { name: 'Save draft' })); expect(await screen.findByLabelText('inventory raw')).toHaveValue('');
});
test('a same-path contextual setup link selects the requested editor', async () => {
  function ContextualLink() { const navigate = useNavigate(); return <button onClick={() => navigate('/setup/facility?step=owners')}>Open owner setup</button>; }
  render(<MemoryRouter initialEntries={['/setup/facility?step=horses']}><InputRecoveryProvider><ContextualLink /><Onboarding /></InputRecoveryProvider></MemoryRouter>);
  await screen.findByLabelText('horses raw'); await userEvent.click(screen.getByRole('button', { name: 'Open owner setup' }));
  await screen.findByLabelText('owners raw'); expect(screen.queryByLabelText('horses raw')).toBeNull();
});
test('private-only continue does not complete an empty required step', async () => {
  render(view(Onboarding, '/setup/facility')); await screen.findByLabelText('barn raw'); await userEvent.click(screen.getByTestId('step-next')); await screen.findByLabelText('locations raw');
  expect(api.patch.mock.calls.find(([, body]) => body.step_id === 'barn')[1].status).toBe('in_progress');
});
test('hidden schedules query cannot select the deferred wizard step', async () => {
  render(view(Onboarding, '/setup/facility?step=schedules')); await screen.findByLabelText('barn raw'); expect(screen.queryByTestId('step-nav-schedules')).toBeNull();
});
test('initial loading failure is visible and retry works', async () => {
  api.get.mockRejectedValueOnce(new Error('offline')); render(view(Onboarding, '/setup/facility')); await userEvent.click(await screen.findByRole('button', { name: 'Retry setup' })); await screen.findByLabelText('barn raw');
});
test('lock clears setup and fences late readiness', async () => {
  const late = deferred(); api.get.mockImplementation(path => path === '/onboarding/readiness' ? late.promise : Promise.resolve({ data: path.endsWith('steps') ? { steps } : progress }));
  render(view(Onboarding, '/setup/facility')); await act(async () => { await sealRecovery(); late.resolve({ data: readiness }); }); await screen.findByText(/Setup is locked/); expect(screen.queryByTestId('onboarding-page')).toBeNull();
});
test('account and facility change remounts raw inputs and pins new requests', async () => {
  const v = render(view(Onboarding, '/setup/facility')); await userEvent.type(await screen.findByLabelText('barn raw'), 'Private A');
  mockUser = { id: 'other', barn_id: 'barn-b', role: 'barn_owner' }; v.rerender(view(Onboarding, '/setup/facility'));
  expect(await screen.findByLabelText('barn raw')).toHaveValue(''); await waitFor(() => expect(api.get).toHaveBeenCalledWith('/onboarding/steps', { _expectedUser: 'other', _expectedBarn: 'barn-b' }));
});
test('bulk import resumes exact kind and guards kind switching', async () => {
  render(view(BulkImport, '/settings/import?kind=inventory')); await userEvent.type(await screen.findByLabelText('inventory raw'), 'Raw CSV');
  await userEvent.selectOptions(screen.getByTestId('bulk-import-kind'), 'owners'); await screen.findByRole('alertdialog'); expect(screen.getByTestId('bulk-import-kind')).toHaveValue('inventory');
  await userEvent.click(screen.getByRole('button', { name: 'Save draft' })); expect(await screen.findByLabelText('owners raw')).toHaveValue(''); expect(api.post).not.toHaveBeenCalled();
});
test('bulk import keeps current kind when preservation fails and reports partial counts', async () => {
  mockPreserve.mockRejectedValue(new Error('disk unavailable')); render(view(BulkImport, '/settings/import?kind=owners')); await userEvent.type(await screen.findByLabelText('owners raw'), 'CSV input');
  await userEvent.selectOptions(screen.getByTestId('bulk-import-kind'), 'inventory'); await userEvent.click(screen.getByRole('button', { name: 'Save draft' })); await screen.findByRole('alert'); expect(screen.getByTestId('bulk-import-kind')).toHaveValue('owners');
  await userEvent.click(screen.getByRole('button', { name: 'Stay' })); await userEvent.click(screen.getByRole('button', { name: 'Report partial result' })); expect(screen.getByTestId('bulk-import-result')).toHaveTextContent('2 unresolved errors'); expect(screen.getByTestId('bulk-import-result')).toHaveTextContent('Partial import');
});
test('already active bulk recurring import stays available and clears on lock', async () => {
  render(view(BulkImport, '/settings/import?kind=recurring_schedules')); await screen.findByLabelText('recurring_schedules raw'); await act(async () => { await sealRecovery(); }); await screen.findByText(/Import is locked/); expect(screen.queryByLabelText('recurring_schedules raw')).toBeNull();
});
test('an invitation not yet accepted is shown apart and never counted as done', async () => {
  // FF-05-R001: pending approvals are listed on their own; the staff step is not complete because of them.
  const withPending = { ...readiness, pending_approvals: [{ kind: 'staff_invite', step_id: 'staff', id: 'inv-1', email: 'groom@example.com', role: 'barn_staff', reason: 'Invited; counts once they accept.' }] };
  api.get.mockImplementation(async path => ({ data: path === '/onboarding/steps' ? { steps } : path === '/onboarding/progress' ? progress : path === '/onboarding/readiness' ? withPending : { kinds: [] } }));
  render(view(Onboarding, '/setup/facility')); await screen.findByLabelText('barn raw');
  expect(screen.getByTestId('setup-readiness-pending')).toHaveTextContent('Waiting on 1 person');
  expect(screen.getByTestId('setup-pending-inv-1')).toHaveTextContent('groom@example.com (barn staff): Invited; counts once they accept.');
  expect(progress.steps.staff).toBeUndefined();
});

test('horses with no owner are listed as a to-do until an owner is set (C66)', async () => {
  const withOwnerNeeded = { ...readiness, owner_needed: [{ horse_id: 'h-1', name: 'Juniper', reason: 'No owner is set for this horse.' }] };
  api.get.mockImplementation(async path => ({ data: path === '/onboarding/steps' ? { steps } : path === '/onboarding/progress' ? progress : path === '/onboarding/readiness' ? withOwnerNeeded : { kinds: [] } }));
  render(view(Onboarding, '/setup/facility')); await screen.findByLabelText('barn raw');
  expect(screen.getByTestId('setup-readiness-owner-needed')).toHaveTextContent('Owner needed for 1 horse');
  expect(screen.getByTestId('setup-owner-needed-h-1')).toHaveTextContent('Juniper');
});
