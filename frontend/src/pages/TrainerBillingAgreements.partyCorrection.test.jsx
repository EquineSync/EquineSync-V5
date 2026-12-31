import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { api } from '../lib/api';
import TrainerBillingAgreements from './TrainerBillingAgreements';

jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
jest.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'trainer', barn_id: 'barn', role: 'trainer', minor_status: 'adult' } }),
}));
jest.mock('../hooks/useProtectedDraft', () => ({
  __esModule: true,
  default: () => ({ ready: true, status: 'ready', preserve: async () => true, complete: async () => true }),
}));

const path = '/billing/trainer-bindings';
const refusal = 'Start a new agreement to change the payer or beneficiary.';
const originalVersion = {
  version: 1, source_reference: 'original-source', source_version: '1', status: 'accepted',
  reviewed_terms: 'Original private riding lessons.', payer_user_id: 'original-payer',
  beneficiary: { kind: 'rider', id: 'rider' }, beneficiary_name: 'Synthetic Rider',
  price_cents: 12000, currency: 'USD', cadence: 'monthly', allowance_count: 0,
  allowance_unit: 'lessons', allowance_period: 'not_included', effective_from: '2026-12-01',
};
const original = {
  id: 'original', program_id: 'program', program_name: 'Riding program', status: 'active',
  current_version: 1, versions: [originalVersion],
};
const separate = {
  ...original, id: 'separate', current_version: null,
  versions: [{ ...originalVersion, payer_user_id: 'new-payer', status: 'pending',
    source_reference: 'new-source', reviewed_terms: 'Private riding lessons under the new payer.' }],
};
const edit = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const confirm = () => screen.getByLabelText(/I reviewed the source/);
const record = () => screen.getByRole('button', { name: 'Record for adult review' });

test('a trainer corrects a refused party amendment to New agreement with the same request ID and one confirmed submission', async () => {
  let completed = false;
  let acknowledge;
  api.get.mockImplementation(async (url) => {
    if (url !== path) throw new Error('Unexpected read');
    return { data: {
      programs: [{ id: 'program', name: 'Riding program' }],
      payers: [{ id: 'original-payer', full_name: 'Original adult' }, { id: 'new-payer', full_name: 'New adult' }],
      beneficiaries: [{ kind: 'rider', id: 'rider', name: 'Synthetic Rider' }],
      agreements: completed ? [original, separate] : [original],
    } };
  });
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: refusal } } })
    .mockImplementationOnce(() => new Promise((resolve) => {
      acknowledge = () => { completed = true; resolve({ data: { state: 'complete' } }); };
    }));
  render(<MemoryRouter><TrainerBillingAgreements /></MemoryRouter>);
  await screen.findByText('Record Reviewed Agreement');
  const originalBefore = screen.getByRole('article').textContent;
  expect(originalBefore).toContain('Version 1: accepted');
  edit('Program', 'program');
  edit('Agreement', 'original');
  edit('Adult payer', 'new-payer');
  edit('Services for', 'rider:rider');
  edit('Source agreement reference', 'new-source');
  edit('Source version', '1');
  edit('Trainer service amount', '120');
  edit('Reviewed terms', separate.versions[0].reviewed_terms);
  fireEvent.click(confirm());
  fireEvent.click(record());
  await screen.findByText(refusal);
  expect(screen.getByRole('article').textContent).toBe(originalBefore);
  const [firstPath, first, context] = api.post.mock.calls[0];
  expect(firstPath).toBe(path);
  expect(context).toMatchObject({ _expectedUser: 'trainer', _expectedBarn: 'barn' });
  expect(first).toMatchObject({ agreement_id: 'original', request_id: expect.stringMatching(/\S/),
    payer_user_id: 'new-payer', beneficiary: { kind: 'rider', id: 'rider' } });

  const picker = screen.getByLabelText('Agreement');
  fireEvent.change(picker, { target: { value: within(picker).getByRole('option', { name: 'New agreement' }).value } });
  expect(confirm()).not.toBeChecked();
  fireEvent.click(record());
  await screen.findByText(/then confirm your source review/);
  fireEvent.click(confirm());
  expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(record());
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1]).toEqual([path, { ...first, agreement_id: null }, context]);
  expect(screen.getByRole('button', { name: 'Check saved agreement request' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Check saved agreement request' }));
  await act(async () => acknowledge());

  const pending = await screen.findByText('Version 1: pending · Synthetic Rider');
  expect(within(pending.closest('article')).getByText('Agreement new-source (1)')).toBeVisible();
  const accepted = screen.getByText('Agreement original-source (1)').closest('article');
  expect(accepted.textContent).toBe(originalBefore);
  expect(screen.getAllByRole('article')).toHaveLength(2);
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.get.mock.calls.map(([url]) => url)).toEqual([path, path]);
});
