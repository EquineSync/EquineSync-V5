import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
jest.mock('../components/PrivateCustodyControls',()=>()=>null);
import PrivateDrafts, { privateDraftHome } from './PrivateDrafts';
import { api } from '../lib/api';
import { registerRecoveryLifecycle } from '../lib/recoveryLifecycle';
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => 'barn' } }));
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: { id: 'self', role: 'barn_manager', barn_id: 'barn' } }) }));
jest.mock('../lib/recoveryLifecycle', () => ({ registerRecoveryLifecycle: jest.fn(() => jest.fn()) }));
const row = { draft_id: 'draft-a', adapter: 'support_ticket', revision: 2, state: 'discarded', can_restore: true, can_export: true };
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
beforeEach(() => { jest.clearAllMocks(); registerRecoveryLifecycle.mockReturnValue(jest.fn()); api.get.mockResolvedValue({ data: { items: [row], next_after: null } }); api.post.mockResolvedValue({ data: { restored: true } }); });
const mount = () => render(<MemoryRouter><PrivateDrafts /></MemoryRouter>);
test('restoration requires fresh explicit selection and never submits a domain action', async () => {
  mount(); const restore = await screen.findByRole('button', { name: 'Restore draft' });
  expect(restore).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('checkbox')); await userEvent.click(restore);
  await screen.findByText(/Draft restored/);
  expect(api.post.mock.calls).toEqual([['/recovery-drafts/draft-a/restore', { expected_revision: 2 }, { _expectedUser: 'self', _expectedBarn: 'barn' }]]);
});
test('a conflict leaves the draft visible and exposes the server hold', async () => {
  api.post.mockRejectedValue({ response: { data: { detail: { message: 'Another active draft exists.' } } } });
  mount(); await screen.findByRole('checkbox'); await userEvent.click(screen.getByRole('checkbox')); await userEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
  await screen.findByRole('alert'); expect(screen.getByRole('alert')).toHaveTextContent('Another active draft exists.');
  expect(screen.getByRole('heading', { name: 'support ticket' })).toBeInTheDocument();
});
test('catalogue pagination and state changes are scoped and reset confirmation', async () => {
  api.get.mockResolvedValueOnce({ data: { items: [row], next_after: 'draft-a' } }).mockResolvedValueOnce({ data: { items: [{ ...row, draft_id: 'draft-b', adapter: 'ai_intake' }], next_after: null } }).mockResolvedValue({ data: { items: [row] } });
  mount(); await userEvent.click(await screen.findByRole('button', { name: 'Load more drafts' })); await screen.findByRole('heading', { name: 'ai intake' });
  expect(api.get.mock.calls[1][1]).toMatchObject({ _expectedUser: 'self', _expectedBarn: 'barn', params: { after: 'draft-a', state: 'active' } });
  await userEvent.click(screen.getAllByRole('checkbox')[0]); await userEvent.selectOptions(screen.getByLabelText('Draft state'), 'discarded');
  await waitFor(() => expect(screen.getAllByRole('checkbox')).toHaveLength(1)); expect(screen.getByRole('checkbox')).not.toBeChecked();
});
test('authentication lock clears metadata and fences delayed catalogue responses', async () => {
  const pending = deferred(); api.get.mockImplementation(() => pending.promise); mount();
  await act(async () => { await registerRecoveryLifecycle.mock.calls[0][0].seal(); pending.resolve({ data: { items: [row] } }); });
  expect(screen.getByText(/Sign in again/)).toBeInTheDocument(); expect(screen.queryByRole('heading', { name: 'support ticket' })).toBeNull();
});
test('expired drafts offer neither restoration nor export', async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...row, can_restore: false, can_export: false }] } }); mount();
  expect(await screen.findByRole('button', { name: 'Export private draft' })).toBeDisabled(); expect(screen.queryByRole('checkbox')).toBeNull();
});

test('draft links return trainers and role profiles to their actual editor', () => {
  expect(privateDraftHome('trainer_billing_binding')).toBe('/billing/trainer-agreements');
  // FF-10-R010: the medication order form is on the horse profile's Medications tab (the only place it is offered).
  expect(privateDraftHome('medication_order', 'h 1', null, 'barn_manager')).toBe('/horses/h%201?tab=medications&careDraft=medication_order');
  expect(privateDraftHome('trainer_legacy_binding', 'trainer program')).toBe('/billing/trainer-agreements?legacyProgram=trainer%20program');
  expect(privateDraftHome('role_profile_barn_owner')).toBe('/role-intake/barn-owner');
  expect(privateDraftHome('role_profile_staff')).toBe('/role-intake/staff');
});

test('restored active draft never implies a discard expiry deadline', async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...row, state: 'active', can_restore: false, restore_until: '2026-11-13' }] } });
  mount(); await screen.findByRole('heading', { name: 'support ticket' });
  expect(screen.queryByText(/Recovery window ends/)).toBeNull();
});


test('setup draft links keep the exact editor kind and imports use the import route', () => {
  expect(privateDraftHome('onboarding_barn', 'barn')).toBe('/setup/facility?step=barn');
  expect(privateDraftHome('onboarding_crud', 'inventory')).toBe('/setup/facility?step=inventory');
  expect(privateDraftHome('onboarding_records', 'owners')).toBe('/setup/facility?step=owners');
  expect(privateDraftHome('onboarding_operations', 'equipment')).toBe('/setup/facility?step=operations_setup');
  expect(privateDraftHome('onboarding_staff', 'barn')).toBe('/setup/facility?step=staff');
  expect(privateDraftHome('onboarding_csv', 'training_logs')).toBe('/settings/import?kind=training_logs');
});

test('care and finance recovery links retain their exact horse, section and source record',()=>{
  expect(privateDraftHome('care_editor_profile','horse-a','feeding')).toBe('/horses/horse-a?tab=care&careDraft=profile&record=feeding');
  expect(privateDraftHome('care_editor_visibility_template','barn')).toBe('/horses?careDraft=visibility_template');
  expect(privateDraftHome('care_editor_passport','horse-a')).toBe('/horses/horse-a?tab=identity&careDraft=passport');
  expect(privateDraftHome('care_editor_incident','incident-a')).toBe('/incidents?incidentId=incident-a');
  expect(privateDraftHome('provider_finance')).toBe('/service-provider/invoices');
});

test('owner and administration drafts open permitted mounted editors',()=>{
  expect(privateDraftHome('care_editor_access_ledger','horse',null,'horse_owner')).toBe('/owner/horses/horse?tab=ledger');
  expect(privateDraftHome('care_editor_access_lease','horse',null,'barn_manager')).toBe('/horses/horse?tab=leasee');
  expect(privateDraftHome('admin_support_editor','ticket')).toBe('/admin/portal/support?ticket=ticket');
  expect(privateDraftHome('admin_facility_editor','barn')).toBe('/admin/portal/facilities?facility=barn');
  expect(privateDraftHome('document_editor_upload','horse',null,'barn_manager')).toBe('/horses/horse?tab=care');
  expect(privateDraftHome('quick_add_staff_scheduling')).toBe('/staff');
  expect(privateDraftHome('quick_add_document_scans')).toBe('/mobile-readiness');
  expect(privateDraftHome('quick_add_unknown')).toBeNull();
});

test('turnout catalogue names the actual editor and retains exact occurrence/source', async () => {
  const source = 'a'.repeat(64);
  expect(privateDraftHome('engine_turnout', 'previous turnout', source)).toBe(`/turnout?recoverTask=previous%20turnout&recoverSource=${source}`);
  api.get.mockResolvedValue({ data: { items: [{ ...row, adapter: 'engine_turnout', subject_id: 'previous turnout', record_id: source, state: 'active', can_restore: false }] } });
  mount(); await screen.findByRole('heading', { name: 'Turnout record' });
  expect(screen.getByRole('link', { name: 'Open editor' })).toHaveAttribute('href', `/turnout?recoverTask=previous%20turnout&recoverSource=${source}`);
  expect(api.post).not.toHaveBeenCalled();
});


test('lesson completion recovery returns to the ordinary Lessons page',()=>{
  expect(privateDraftHome('lesson_completion','lesson-1','lesson-1','trainer')).toBe('/lessons');
});
