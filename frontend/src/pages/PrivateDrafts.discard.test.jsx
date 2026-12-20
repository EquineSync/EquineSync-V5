// The lead on #1700 (18 Dec 2026, 7825164368): a way out of any draft that locks its form. Private drafts offers
// Discard on each active draft, asks once, and uses the existing DELETE /recovery-drafts/{id} exactly as the server
// allows it: refused while anything is held or being sent, and the screen says so in the server's words.
import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
jest.mock('../components/PrivateCustodyControls', () => () => null);
import PrivateDrafts from './PrivateDrafts';
import { api } from '../lib/api';
import { registerRecoveryLifecycle } from '../lib/recoveryLifecycle';
jest.mock('../lib/api', () => ({
  api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, activeBarn: { get: () => 'barn' },
}));
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'self', role: 'barn_manager', barn_id: 'barn' } }),
}));
jest.mock('../lib/recoveryLifecycle', () => ({ registerRecoveryLifecycle: jest.fn(() => jest.fn()) }));

const locked = { draft_id: 'draft-i', adapter: 'quick_add_incident', revision: 1, state: 'active', can_export: true };
const QUESTION = 'Discard this draft? It moves to your discarded drafts.';
const HELD = "Check the submitted action's outcome before discarding its recovery copy.";
const CHANGED = 'This draft changed before it could be discarded.';
const config = { _expectedUser: 'self', _expectedBarn: 'barn' };
const refusal = (code, message) => ({ response: { status: 409, data: { detail: { code, message } } } });
beforeEach(() => {
  jest.clearAllMocks();
  registerRecoveryLifecycle.mockReturnValue(jest.fn());
  api.get.mockResolvedValue({ data: { items: [locked], next_after: null } });
  api.delete.mockResolvedValue({ data: { draft_id: 'draft-i', discarded: true, revision: 2 } });
});
const mount = () => render(<MemoryRouter><PrivateDrafts /></MemoryRouter>);
const discardOnce = async () => {
  await userEvent.click(await screen.findByRole('button', { name: 'Discard draft' }));
  await userEvent.click(screen.getByRole('button', { name: 'Discard' }));
};

test('Discard asks once, then deletes the draft at its revision and takes it off the list', async () => {
  mount();
  await userEvent.click(await screen.findByRole('button', { name: 'Discard draft' }));
  // The question names the group, and focus starts on the safe choice.
  expect(screen.getByRole('group', { name: QUESTION })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Keep' })).toHaveFocus();
  expect(api.delete).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('button', { name: 'Discard' }));
  // The notice promises nothing more: the page already says discarded drafts can be restored within 30 days, and
  // each discarded row shows its recovery window.
  const notice = await screen.findByText('Draft discarded.');
  expect(notice).toHaveFocus();
  expect(api.delete.mock.calls)
    .toEqual([['/recovery-drafts/draft-i', { ...config, params: { expected_revision: 1 } }]]);
  expect(screen.queryByRole('heading', { name: 'quick add incident' })).toBeNull();
});

test('Keep leaves the draft as it was', async () => {
  mount();
  await userEvent.click(await screen.findByRole('button', { name: 'Discard draft' }));
  await userEvent.click(screen.getByRole('button', { name: 'Keep' }));
  expect(api.delete).not.toHaveBeenCalled();
  expect(screen.queryByText(QUESTION)).toBeNull();
  expect(screen.getByRole('heading', { name: 'quick add incident' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Discard draft' })).toHaveFocus();
});

test('a draft with an action still being sent keeps Discard off and says why in the server\'s words', async () => {
  api.delete.mockRejectedValue(refusal('recovery_submission_unresolved', HELD));
  mount();
  await discardOnce();
  const row = screen.getByRole('listitem');
  await within(row).findByText(HELD);
  // Off, but still reachable: the button keeps focus and carries the reason, which is announced, not alarmed.
  const button = within(row).getByRole('button', { name: 'Discard draft' });
  expect(button).toHaveAttribute('aria-disabled', 'true');
  expect(button).toHaveAccessibleDescription(HELD);
  expect(button).toHaveFocus();
  expect(within(row).getByRole('status')).toHaveTextContent(HELD);
  expect(screen.queryByRole('alert')).toBeNull();
  await userEvent.click(button);
  expect(screen.queryByText(QUESTION)).toBeNull();
  expect(api.delete).toHaveBeenCalledTimes(1);
});

test('Refresh drafts asks the server again: a held reason and an open question are not kept', async () => {
  api.delete.mockRejectedValueOnce(refusal('recovery_submission_unresolved', HELD));
  api.get.mockResolvedValueOnce({ data: { items: [locked], next_after: null } })
    .mockResolvedValue({ data: { items: [{ ...locked, revision: 2 }], next_after: null } });
  mount();
  await discardOnce();
  await screen.findByText(HELD);
  await userEvent.click(screen.getByRole('button', { name: 'Refresh drafts' }));
  await waitFor(() => expect(screen.queryByText(HELD)).toBeNull());
  expect(screen.getByRole('button', { name: 'Discard draft' })).not.toHaveAttribute('aria-disabled');
  await userEvent.click(screen.getByRole('button', { name: 'Discard draft' }));
  await userEvent.click(screen.getByRole('button', { name: 'Refresh drafts' }));
  await waitFor(() => expect(screen.queryByText(QUESTION)).toBeNull());
});

test('a draft that changed first says to refresh, and the next Discard uses its newest revision', async () => {
  api.delete.mockRejectedValueOnce(refusal('recovery_conflict', CHANGED));
  api.get.mockResolvedValueOnce({ data: { items: [locked], next_after: null } })
    .mockResolvedValue({ data: { items: [{ ...locked, revision: 2 }], next_after: null } });
  mount();
  await discardOnce();
  expect(await screen.findByRole('alert')).toHaveTextContent(`${CHANGED} Refresh the list before trying again.`);
  await userEvent.click(screen.getByRole('button', { name: 'Refresh drafts' }));
  await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  await discardOnce();
  await screen.findByText('Draft discarded.');
  expect(api.delete.mock.calls[1])
    .toEqual(['/recovery-drafts/draft-i', { ...config, params: { expected_revision: 2 } }]);
});

test('a discarded draft is not offered Discard again', async () => {
  const discarded = { ...locked, state: 'discarded', can_restore: true };
  api.get.mockResolvedValue({ data: { items: [discarded], next_after: null } });
  mount();
  await screen.findByRole('heading', { name: 'quick add incident' });
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Discard draft' })).toBeNull());
});

test('a draft with no server revision is not offered Discard', async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...locked, revision: undefined }], next_after: null } });
  mount();
  await screen.findByRole('heading', { name: 'quick add incident' });
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Discard draft' })).toBeNull());
});
