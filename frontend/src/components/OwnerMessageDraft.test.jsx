import React from 'react';
import { render, screen, fireEvent, act } from '@testing-library/react';
import OwnerMessageDraft from './OwnerMessageDraft';
import { api } from '../lib/api';
let mockUser;
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn() } }));
// Stable like the real hook's memoized config.
jest.mock('../hooks/useOperationalRecovery', () => { const scope = { capture: () => () => true, requestConfig: {} }; return { useOperationalContext: () => scope }; });
const draft = { horse_id: 'h1', subject: 'Moving the lesson', body: 'Could we move it?' };
const ok = { draft, sent: false, recipients_drafted: false };
beforeEach(() => { mockUser = { id: 'o', role: 'horse_owner' }; jest.clearAllMocks(); api.get.mockResolvedValue({ data: { enabled: true, configured: true, may_draft: true } }); });
const type = async () => {
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'ask to move the lesson' } });
  fireEvent.click(screen.getByText('Draft my message'));
};

test('fills only a subject and message, once', async () => {
  const fill = jest.fn(() => true); api.post.mockResolvedValue({ data: ok });
  render(<OwnerMessageDraft horseId="h1" fill={fill} />);
  await type();
  await screen.findByText(/Nothing has been sent/);
  expect(fill).toHaveBeenCalledWith({ subject: 'Moving the lesson', body: 'Could we move it?' });
  expect(api.post).toHaveBeenCalledTimes(1);
});

test('a held send is never overwritten and says so', async () => {
  const fill = jest.fn(() => false); api.post.mockResolvedValue({ data: ok });
  render(<OwnerMessageDraft horseId="h1" fill={fill} />);
  await type();
  await screen.findByText(/Finish or check the message being sent/);
});

test.each([['sent', { sent: true }], ['with recipients', { recipients_drafted: true }], ['for another horse', { draft: { ...draft, horse_id: 'h2' } }]])(
  'an answer %s is refused', async (_n, change) => {
    const fill = jest.fn(); api.post.mockResolvedValue({ data: { ...ok, ...change } });
    render(<OwnerMessageDraft horseId="h1" fill={fill} />);
    await type();
    await screen.findByText(/No draft was made/);
    expect(fill).not.toHaveBeenCalled();
  });

test('a lost answer keeps the request id for the next try', async () => {
  api.post.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ data: ok });
  render(<OwnerMessageDraft horseId="h1" fill={jest.fn(() => true)} />);
  await type();
  await screen.findByText(/not known yet/);
  fireEvent.click(screen.getByText('Draft my message'));
  await screen.findByText(/Nothing has been sent/);
  expect(api.post.mock.calls[0][1].request_id).toBe(api.post.mock.calls[1][1].request_id);
});

test.each([['staff', { id: 's', role: 'barn_manager' }]])('nothing shows for %s and nothing is asked', (_n, user) => {
  mockUser = user;
  render(<OwnerMessageDraft horseId="h1" fill={jest.fn()} />);
  expect(screen.queryByLabelText(/in your own words/)).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test('nothing shows without coverage or when switched off', async () => {
  let answered; api.get.mockReturnValue(new Promise(r => { answered = r; }));
  render(<OwnerMessageDraft horseId="h1" fill={jest.fn()} />);
  await act(async () => answered({ data: { enabled: true, configured: true, may_draft: false } }));
  expect(screen.queryByLabelText(/in your own words/)).not.toBeInTheDocument();
});

test('a draft the compose box could not take keeps its request, so trying again replays it', async () => {
  const fill = jest.fn().mockReturnValueOnce(false).mockReturnValueOnce(true);
  api.post.mockResolvedValue({ data: ok });
  render(<OwnerMessageDraft horseId="h1" fill={fill} />);
  await type();
  await screen.findByText(/Finish or check the message being sent/);
  fireEvent.click(screen.getByText('Draft my message'));
  await screen.findByText(/Nothing has been sent/);
  expect(api.post.mock.calls[0][1].request_id).toBe(api.post.mock.calls[1][1].request_id);
});
