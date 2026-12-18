// The lead on #1700 (18 Dec 2026, 7825164368): a way out of any draft that locks its form. Private drafts offers Discard
// on each active draft, asks once, and uses the existing DELETE /recovery-drafts/{id} exactly as the server allows it:
// refused while anything is held or being sent, and the screen says so in the server's words.
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
jest.mock('../components/PrivateCustodyControls', () => () => null);
import PrivateDrafts from './PrivateDrafts';
import { api } from '../lib/api';
import { registerRecoveryLifecycle } from '../lib/recoveryLifecycle';
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, activeBarn: { get: () => 'barn' } }));
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: { id: 'self', role: 'barn_manager', barn_id: 'barn' } }) }));
jest.mock('../lib/recoveryLifecycle', () => ({ registerRecoveryLifecycle: jest.fn(() => jest.fn()) }));

const locked = { draft_id: 'draft-i', adapter: 'quick_add_incident', revision: 1, state: 'active', can_export: true };
const HELD = "Check the submitted action's outcome before discarding its recovery copy.";
const config = { _expectedUser: 'self', _expectedBarn: 'barn' };
beforeEach(() => {
  jest.clearAllMocks();
  registerRecoveryLifecycle.mockReturnValue(jest.fn());
  api.get.mockResolvedValue({ data: { items: [locked], next_after: null } });
  api.delete.mockResolvedValue({ data: { draft_id: 'draft-i', discarded: true, revision: 2 } });
});
const mount = () => render(<MemoryRouter><PrivateDrafts /></MemoryRouter>);

test('Discard asks once, then deletes the draft at its revision and takes it off the list', async () => {
  mount();
  await userEvent.click(await screen.findByRole('button', { name: 'Discard draft' }));
  expect(screen.getByText('Discard this draft? Your words in it are deleted.')).toBeInTheDocument();
  expect(api.delete).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('button', { name: 'Discard' }));
  await screen.findByText(/Draft discarded/);
  expect(api.delete.mock.calls).toEqual([['/recovery-drafts/draft-i', { ...config, params: { expected_revision: 1 } }]]);
  expect(screen.queryByRole('heading', { name: 'quick add incident' })).toBeNull();
});

test('Keep leaves the draft as it was', async () => {
  mount();
  await userEvent.click(await screen.findByRole('button', { name: 'Discard draft' }));
  await userEvent.click(screen.getByRole('button', { name: 'Keep' }));
  expect(api.delete).not.toHaveBeenCalled();
  expect(screen.queryByText('Discard this draft? Your words in it are deleted.')).toBeNull();
  expect(screen.getByRole('heading', { name: 'quick add incident' })).toBeInTheDocument();
});

test('a draft with an action still being sent keeps Discard off and says why in the server\'s words', async () => {
  api.delete.mockRejectedValue({ response: { status: 409, data: { detail: { code: 'recovery_submission_unresolved', message: HELD } } } });
  mount();
  await userEvent.click(await screen.findByRole('button', { name: 'Discard draft' }));
  await userEvent.click(screen.getByRole('button', { name: 'Discard' }));
  await screen.findByText(HELD);
  expect(screen.getByRole('button', { name: 'Discard draft' })).toBeDisabled();
  expect(screen.getByRole('heading', { name: 'quick add incident' })).toBeInTheDocument();
});

test('a discarded draft is not offered Discard again', async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...locked, state: 'discarded', can_restore: true }], next_after: null } });
  mount();
  await screen.findByRole('heading', { name: 'quick add incident' });
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Discard draft' })).toBeNull());
});
