import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import CareObservationQueue from './CareObservationQueue';
import { api } from '../lib/api';
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock('../hooks/useOperationalRecovery', () => { const scope = { capture: () => () => true, requestConfig: {}, locked: false }; return { useOperationalContext: () => scope, operationError: () => 'Refused' }; });
const row = { id: 'p1', horse_id: 'h1', horse_name: 'June', source_quote: 'June has a small cut on her left fore', version: 'a'.repeat(64), status: 'pending' };
const serve = (caps, rows = [row]) => api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/capabilities') ? caps : { proposals: rows } }));
const show = () => render(<MemoryRouter><CareObservationQueue /></MemoryRouter>);
beforeEach(() => { jest.clearAllMocks(); api.post.mockResolvedValue({ data: { ok: true } }); });

test('only a care editor sees the queue', async () => {
  serve({ enabled: true, may_walk: true, may_review_care: false });
  show();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  expect(screen.queryByText('Care observations to review')).toBeNull();
});

test('recording needs the editor to choose fine or needs attention, with no default, and confirm', async () => {
  serve({ enabled: true, may_walk: true, may_review_care: true });
  show();
  await screen.findByText(row.source_quote);
  const record = screen.getByText("Record on the horse's daily checks");
  expect(screen.getByLabelText('Fine')).not.toBeChecked();
  expect(screen.getByLabelText(/Needs attention/)).not.toBeChecked();
  fireEvent.click(screen.getByRole('checkbox'));
  expect(record).toBeDisabled();  // confirmed, but no status chosen yet
  fireEvent.click(screen.getByLabelText('Fine'));
  fireEvent.click(record);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith('/ai/barn-walk/proposals/p1/record', { expected_version: row.version, status: 'ok', confirm_exact_item: true }, {}));
});

test('dismissing needs a reason and sends it', async () => {
  serve({ enabled: true, may_walk: true, may_review_care: true });
  show();
  await screen.findByText(row.source_quote);
  const dismiss = screen.getByText('Dismiss');
  fireEvent.change(screen.getByLabelText('Reason to dismiss'), { target: { value: 'ok' } });
  expect(dismiss).toBeDisabled();
  fireEvent.change(screen.getByLabelText('Reason to dismiss'), { target: { value: '  Old scar, vet saw it ' } });
  fireEvent.click(dismiss);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith('/ai/barn-walk/proposals/p1/dismiss', { expected_version: row.version, reason: 'Old scar, vet saw it' }, {}));
});

test('an empty queue says so', async () => {
  serve({ enabled: true, may_walk: true, may_review_care: true }, []);
  show();
  await screen.findByText('No care observations are waiting.');
});
