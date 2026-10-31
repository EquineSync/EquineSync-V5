import React from 'react';
import { render, screen, fireEvent, act } from '@testing-library/react';
import IncidentDraft from './IncidentDraft';
import { api } from '../lib/api';
let mockUser;
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn() } }));
// Stable like the real hook's memoized config.
jest.mock('../hooks/useOperationalRecovery', () => { const scope = { capture: () => () => true, requestConfig: {} }; return { useOperationalContext: () => scope }; });
const draft = { horse_id: 'h1', type: 'kick', title: 'Kick at the gate', occurred_at: '2026-10-31T09:00', description: 'June kicked out at the gate.' };
const ok = { draft, saved: false, notified: false, severity_drafted: false };
const on = { enabled: true, configured: true, may_draft: true };
beforeEach(() => { mockUser = { id: 's', role: 'groom' }; jest.clearAllMocks(); api.get.mockResolvedValue({ data: on }); });
const type = async (text = 'June kicked out at the gate') => {
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: text } });
  fireEvent.click(screen.getByText('Draft the form'));
};

test('fills only what, where, when and who, once, and says severity is theirs', async () => {
  const fill = jest.fn(); api.post.mockResolvedValue({ data: ok });
  render(<IncidentDraft horseId="h1" fill={fill} />);
  await type();
  await screen.findByText(/set the severity yourself/);
  expect(fill).toHaveBeenCalledWith({ type: 'kick', title: 'Kick at the gate', occurred_at: '2026-10-31T09:00', description: 'June kicked out at the gate.' });
  expect(api.post).toHaveBeenCalledTimes(1);
});

test('drafts with no horse chosen', async () => {
  const fill = jest.fn(); api.post.mockResolvedValue({ data: { ...ok, draft: { ...draft, horse_id: null } } });
  render(<IncidentDraft horseId="" fill={fill} />);
  await type('The fence rail is down');
  await screen.findByText(/Check every field/);
  expect(api.get.mock.calls[0][1].params).toEqual({});
  expect(api.post.mock.calls[0][1].horse_id).toBeNull();
});

test.each([['notified', { notified: true }], ['severity drafted', { severity_drafted: true }], ['another horse', { draft: { ...draft, horse_id: 'h2' } }]])(
  'an answer that is %s is refused', async (_n, change) => {
    const fill = jest.fn(); api.post.mockResolvedValue({ data: { ...ok, ...change } });
    render(<IncidentDraft horseId="h1" fill={fill} />);
    await type();
    await screen.findByText(/No draft was made/);
    expect(fill).not.toHaveBeenCalled();
  });

test('an answer for a horse no longer on the form is dropped', async () => {
  const fill = jest.fn(); let answer;
  api.post.mockReturnValue(new Promise(r => { answer = r; }));
  const view = render(<IncidentDraft horseId="h1" fill={fill} />);
  await type();
  view.rerender(<IncidentDraft horseId="h2" fill={fill} />);
  await act(async () => answer({ data: ok }));
  expect(fill).not.toHaveBeenCalled();
});

test.each([['a lost answer', new Error('network')], ['an unknown provider outcome', { response: { status: 502, data: { detail: { code: 'provider_outcome_unknown' } } } }]])(
  '%s keeps the request id for the next try', async (_n, error) => {
    api.post.mockRejectedValueOnce(error).mockResolvedValueOnce({ data: ok });
    render(<IncidentDraft horseId="h1" fill={jest.fn()} />);
    await type();
    await screen.findByText(/not known yet/);
    fireEvent.click(screen.getByText('Draft the form'));
    await screen.findByText(/Check every field/);
    expect(api.post.mock.calls[0][1].request_id).toBe(api.post.mock.calls[1][1].request_id);
  });

test.each([['running', /still being made/], ['extraction_outcome_unknown', /outcome is unknown/]])(
  'a replay of a %s job keeps the request id', async (status, text) => {
    api.post.mockResolvedValueOnce({ data: { ...ok, job: { status }, draft: null } }).mockResolvedValueOnce({ data: ok });
    render(<IncidentDraft horseId="h1" fill={jest.fn()} />);
    await type();
    await screen.findByText(text);
    fireEvent.click(screen.getByText('Draft the form'));
    await screen.findByText(/Check every field/);
    expect(api.post.mock.calls[0][1].request_id).toBe(api.post.mock.calls[1][1].request_id);
  });

test('nothing shows when switched off, even after the answer arrives', async () => {
  let answered; api.get.mockReturnValue(new Promise(r => { answered = r; }));
  render(<IncidentDraft horseId="h1" fill={jest.fn()} />);
  await act(async () => answered({ data: { enabled: false, configured: false, may_draft: false } }));
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(screen.queryByLabelText(/in your own words/)).not.toBeInTheDocument();
});

test('nothing shows for a horse owner and nothing is asked', () => {
  mockUser = { id: 'o', role: 'horse_owner' };
  render(<IncidentDraft horseId="h1" fill={jest.fn()} />);
  expect(screen.queryByLabelText(/in your own words/)).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test('sends the device clock and reuses it on a retry', async () => {
  api.post.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ data: ok });
  render(<IncidentDraft horseId="h1" fill={jest.fn()} />);
  await type();
  await screen.findByText(/not known yet/);
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/Check every field/);
  const [first, second] = api.post.mock.calls.map(c => c[1]);
  expect(first.now_local).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/);
  expect(second.now_local).toBe(first.now_local);
});

test('a medication error is suggested, never filled', async () => {
  const fill = jest.fn();
  api.post.mockResolvedValue({ data: { ...ok, draft: { ...draft, type: null }, suggested_type: 'medication_error' } });
  render(<IncidentDraft horseId="h1" fill={fill} />);
  await type('Gave two scoops of bute instead of one');
  await screen.findByText(/choose that type and fill in what was given/);
  expect(fill.mock.calls[0][0].type).toBeUndefined();
});
