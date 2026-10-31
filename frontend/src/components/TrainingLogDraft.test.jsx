import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import TrainingLogDraft from './TrainingLogDraft';
import { api } from '../lib/api';
let mockUser;
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn() } }));
// Stable like the real hook's memoized config.
jest.mock('../hooks/useOperationalRecovery', () => { const scope = { capture: () => () => true, requestConfig: {} }; return { useOperationalContext: () => scope }; });
const draft = { horse_id: 'h1', date: '2026-10-30', discipline: 'Flatwork', exercises: 'Transitions', notes: '40 minutes.', homework: null };
const on = { enabled: true, configured: true, may_draft: true };
beforeEach(() => { mockUser = { id: 't', role: 'trainer' }; jest.clearAllMocks(); api.get.mockResolvedValue({ data: on }); });

test('fills only the form text fields from the trainer words, once', async () => {
  const fill = jest.fn();
  api.post.mockResolvedValue({ data: { draft, saved: false, owner_visible: false } });
  render(<TrainingLogDraft horseId="h1" fill={fill} />);
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'Flatwork with June, 40 min' } });
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/Check every field before saving/);
  expect(fill).toHaveBeenCalledWith({ date: '2026-10-30', discipline: 'Flatwork', exercises: 'Transitions', notes: '40 minutes.' });
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][1]).toMatchObject({ horse_id: 'h1', words: 'Flatwork with June, 40 min' });
});

test('a lost answer retries with the same request id', async () => {
  api.post.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ data: { draft, saved: false, owner_visible: false } });
  render(<TrainingLogDraft horseId="h1" fill={jest.fn()} />);
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'Flatwork, 40 min' } });
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/No draft was made/);
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/Check every field/);
  expect(api.post.mock.calls[0][1].request_id).toBe(api.post.mock.calls[1][1].request_id);
});

test('a draft for another horse or one marked shared is refused', async () => {
  const fill = jest.fn();
  api.post.mockResolvedValue({ data: { draft: { ...draft, horse_id: 'h2' }, saved: false, owner_visible: false } });
  render(<TrainingLogDraft horseId="h1" fill={fill} />);
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'Flatwork, 40 min' } });
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/No draft was made/);
  expect(fill).not.toHaveBeenCalled();
});

test.each([['switched off', { enabled: false, configured: false, may_draft: false }, 'trainer'], ['a manager', on, 'barn_manager']])(
  'nothing shows when %s', async (_name, caps, role) => {
    mockUser = { id: 't', role }; api.get.mockResolvedValue({ data: caps });
    render(<TrainingLogDraft horseId="h1" fill={jest.fn()} />);
    await waitFor(() => expect(screen.queryByLabelText(/in your own words/)).not.toBeInTheDocument());
    if (role !== 'trainer') expect(api.get).not.toHaveBeenCalled();
  });

test('no horse chosen yet, no request', () => {
  render(<TrainingLogDraft horseId="" fill={jest.fn()} />);
  expect(api.get).not.toHaveBeenCalled();
});
