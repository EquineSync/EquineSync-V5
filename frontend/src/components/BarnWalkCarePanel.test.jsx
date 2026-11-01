import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import BarnWalkCarePanel from './BarnWalkCarePanel';
import { api } from '../lib/api';
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn() } }));
// Stable like the real hook's memoized config.
jest.mock('../hooks/useOperationalRecovery', () => { const scope = { capture: () => () => true, requestConfig: {}, locked: false }; return { useOperationalContext: () => scope, operationError: () => 'Refused' }; });
const QUOTE = 'June has a small cut on her left fore';
const view = (proposal = null) => ({ job_id: 'job', output_version: 'v'.repeat(64), observations: [{ candidate_id: 'c'.repeat(32), source_quote: QUOTE, horse_name: 'June', proposal }] });
const answer = (data) => (url) => Promise.resolve({ data: url === '/horses' ? [{ id: 'h1', name: 'Juniper', barn_name: 'June' }, { id: 'h2', name: 'Clover' }] : data });
beforeEach(() => { jest.clearAllMocks(); });

test('the person chooses the horse and confirms before anything is sent', async () => {
  api.get.mockImplementation(answer(view()));
  api.post.mockResolvedValue({ data: { proposal: { status: 'pending' } } });
  render(<BarnWalkCarePanel jobId="job" />);
  await screen.findByText(QUOTE);
  const send = screen.getByText('Send to a care editor');
  expect(send).toBeDisabled();
  fireEvent.change(screen.getByLabelText(`Horse for ${QUOTE}`), { target: { value: 'h1' } });
  expect(send).toBeDisabled();  // the exact passage and horse are confirmed first
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.click(send);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][0]).toBe('/ai/barn-walk/proposals');
  expect(api.post.mock.calls[0][1]).toEqual({ job_id: 'job', candidate_id: 'c'.repeat(32), horse_id: 'h1', expected_output_version: 'v'.repeat(64), confirm_exact_item: true });
});

test.each([
  ['pending', /Waiting for a care editor; nothing is on the horse's care log yet/],
  ['recorded', /Recorded by a care editor/],
])('a sent observation shows that it is %s and cannot be sent again', async (status, text) => {
  api.get.mockImplementation(answer(view({ status, horse_name: 'June' })));
  render(<BarnWalkCarePanel jobId="job" />);
  await screen.findByText(text);
  expect(screen.queryByText('Send to a care editor')).toBeNull();
});

test('a dismissed observation shows the editor\'s reason', async () => {
  api.get.mockImplementation(answer(view({ status: 'dismissed', horse_name: 'June', dismissed: { reason: 'Old scar' } })));
  render(<BarnWalkCarePanel jobId="job" />);
  await screen.findByText(/Dismissed by a care editor\. Reason: Old scar/);
});
