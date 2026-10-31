import React from 'react';
import { render, screen, fireEvent, act } from '@testing-library/react';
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
  await screen.findByText(/not known yet/);  // a lost answer's outcome is unknown, not a refusal
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/Check every field/);
  expect(api.post.mock.calls[0][1].request_id).toBe(api.post.mock.calls[1][1].request_id);
});

test('a draft for another horse is refused', async () => {
  const fill = jest.fn();
  api.post.mockResolvedValue({ data: { draft: { ...draft, horse_id: 'h2' }, saved: false, owner_visible: false } });
  render(<TrainingLogDraft horseId="h1" fill={fill} />);
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'Flatwork, 40 min' } });
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/No draft was made/);
  expect(fill).not.toHaveBeenCalled();
});

test('nothing shows when switched off, even after the answer arrives', async () => {
  let answered; api.get.mockReturnValue(new Promise(r => { answered = r; }));
  render(<TrainingLogDraft horseId="h1" fill={jest.fn()} />);
  await act(async () => answered({ data: { enabled: false, configured: false, may_draft: false } }));
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(screen.queryByLabelText(/in your own words/)).not.toBeInTheDocument();
});

test('nothing shows for a manager and nothing is asked', () => {
  mockUser = { id: 't', role: 'barn_manager' };
  render(<TrainingLogDraft horseId="h1" fill={jest.fn()} />);
  expect(screen.queryByLabelText(/in your own words/)).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test('a draft marked shared is refused', async () => {
  const fill = jest.fn();
  api.post.mockResolvedValue({ data: { draft, saved: false, owner_visible: true } });
  render(<TrainingLogDraft horseId="h1" fill={fill} />);
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'Flatwork, 40 min' } });
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/No draft was made/);
  expect(fill).not.toHaveBeenCalled();
});

test('an answer for a horse no longer on the form is dropped', async () => {
  const fill = jest.fn(); let answer;
  api.post.mockReturnValue(new Promise(r => { answer = r; }));
  const view = render(<TrainingLogDraft horseId="h1" fill={fill} />);
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'Flatwork, 40 min' } });
  fireEvent.click(screen.getByText('Draft the form'));
  view.rerender(<TrainingLogDraft horseId="h2" fill={fill} />);
  await act(async () => answer({ data: { draft, saved: false, owner_visible: false } }));
  expect(fill).not.toHaveBeenCalled();
});

test('an unknown provider outcome keeps the request id for the next try', async () => {
  api.post.mockRejectedValueOnce({ response: { status: 502, data: { detail: { code: 'provider_outcome_unknown' } } } })
    .mockResolvedValueOnce({ data: { draft, saved: false, owner_visible: false } });
  render(<TrainingLogDraft horseId="h1" fill={jest.fn()} />);
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'Flatwork, 40 min' } });
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/no second draft is made/);
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/Check every field/);
  expect(api.post.mock.calls[0][1].request_id).toBe(api.post.mock.calls[1][1].request_id);
});

test('no horse chosen yet, no request', () => {
  render(<TrainingLogDraft horseId="" fill={jest.fn()} />);
  expect(api.get).not.toHaveBeenCalled();
});

test.each([['running', /still being made/], ['extraction_outcome_unknown', /outcome is unknown/]])(
  'a replay of a %s job keeps the request id', async (status, text) => {
    api.post.mockResolvedValueOnce({ data: { job: { status }, draft: null, saved: false, owner_visible: false } })
      .mockResolvedValueOnce({ data: { draft, saved: false, owner_visible: false } });
    render(<TrainingLogDraft horseId="h1" fill={jest.fn()} />);
    fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'Flatwork, 40 min' } });
    fireEvent.click(screen.getByText('Draft the form'));
    await screen.findByText(text);
    fireEvent.click(screen.getByText('Draft the form'));
    await screen.findByText(/Check every field/);
    expect(api.post.mock.calls[0][1].request_id).toBe(api.post.mock.calls[1][1].request_id);
  });

test('a definite failure frees the request for a fresh try', async () => {
  api.post.mockResolvedValueOnce({ data: { job: { status: 'extraction_failed' }, draft: null, saved: false, owner_visible: false } })
    .mockResolvedValueOnce({ data: { draft, saved: false, owner_visible: false } });
  render(<TrainingLogDraft horseId="h1" fill={jest.fn()} />);
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'Flatwork, 40 min' } });
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/No draft was made/);
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/Check every field/);
  expect(api.post.mock.calls[0][1].request_id).not.toBe(api.post.mock.calls[1][1].request_id);
});

test('a refused answer frees the request, so the next try is a new one', async () => {
  api.post.mockResolvedValueOnce({ data: { draft, saved: true, owner_visible: false } })
    .mockResolvedValueOnce({ data: { draft, saved: false, owner_visible: false } });
  render(<TrainingLogDraft horseId="h1" fill={jest.fn()} />);
  fireEvent.change(await screen.findByLabelText(/in your own words/), { target: { value: 'Flatwork, 40 min' } });
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/No draft was made/);
  fireEvent.click(screen.getByText('Draft the form'));
  await screen.findByText(/Check every field/);
  expect(api.post.mock.calls[0][1].request_id).not.toBe(api.post.mock.calls[1][1].request_id);
});
