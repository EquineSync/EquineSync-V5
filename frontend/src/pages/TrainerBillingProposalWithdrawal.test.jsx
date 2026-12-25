import React from 'react';
import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import TrainerBillingAgreements from './TrainerBillingAgreements';
import {api} from '../lib/api';

jest.mock('../lib/api', () => ({api: {get: jest.fn(), post: jest.fn()}, activeBarn: {get: () => null}}));
let mockUser;
jest.mock('../context/AuthContext', () => ({useAuth: () => ({user: mockUser})}));
jest.mock('../hooks/useProtectedDraft', () => ({__esModule: true, default: () => ({
  status: 'ready', ready: true, preserve: async () => true, complete: async () => true,
})}));
// Finance runs its own invoice/schedule panel below the agreement controls.
jest.mock('../components/TrainerFinancialOperations', () => () => null);
const page = () => <MemoryRouter initialEntries={['/billing/trainer-agreements']}><TrainerBillingAgreements /></MemoryRouter>;
beforeEach(() => {
  jest.resetAllMocks();
  mockUser = {id: 'trainer', role: 'trainer', barn_id: 'barn', minor_status: 'adult'};
});

// These tests script workspace reads and inspect user actions. The native API suite proves the winning write.
const reviewedVersion = {
  version: 1, status: 'accepted', source_reference: 'Winter coaching', source_version: '1',
  reviewed_by: 'trainer', payer_user_id: 'payer', beneficiary_name: 'Morgan',
  price_cents: 12000, currency: 'USD', cadence: 'monthly', allowance_count: 4, allowance_unit: 'lessons',
  allowance_period: 'monthly', effective_from: '2026-12-01', effective_through: '2026-12-31',
  pricing_disclosure: {hash: 'first-quote', quote: {buyer_price_cents: 12840}},
  reviewed_terms: 'Four private lessons per calendar month.',
};
const reviewedAmendment = {
  ...reviewedVersion, version: 2, status: 'pending', source_version: '2', price_cents: 30000,
  allowance_count: 5, effective_from: '2027-01-01', effective_through: '2027-03-31',
  pricing_disclosure: {hash: 'second-quote', quote: {buyer_price_cents: 32100}},
  reviewed_terms: 'Five private lessons per calendar month.',
};
function proposalWorkspace(status, canWithdraw) {
  const program = {id: 'program', trainer_user_id: 'trainer', name: 'Winter coaching', status: 'active', version: 1};
  const staff = mockUser.role === 'trainer';
  return {programs: staff ? [program] : [], payers: [], beneficiaries: [], can_operate: staff, can_review: staff, agreements: [{
    id: 'agreement', revision: status === 'pending' ? 3 : 4, program_id: 'program', program_name: 'Winter coaching',
    status: 'active', can_withdraw_proposal: canWithdraw, ...(canWithdraw ? {current_version: 1} : {}),
    versions: [reviewedVersion, {...reviewedAmendment, status}],
  }]};
}

test('trainer reviews the two exact versions, confirms withdrawal and reloads the recorded decision', async () => {
  api.get.mockResolvedValueOnce({data: proposalWorkspace('pending', true)})
    .mockResolvedValue({data: proposalWorkspace('withdrawn', false)});
  api.post.mockResolvedValue({data: {state: 'complete', agreement_id: 'agreement', version: 2, comparison_version: 1}});
  render(page());
  await screen.findByText('Agreement Winter coaching (2)');
  const withdrawButton = screen.queryByRole('button', {name: /^withdraw proposal$/i});
  expect(withdrawButton).not.toBeNull();
  fireEvent.click(withdrawButton);
  expect(api.post).not.toHaveBeenCalled();
  const review = screen.getByRole('article').textContent;
  for (const expected of ['Version 1', 'Version 2', '120.00 USD', '300.00 USD', '$128.40', '$321.00',
    '4 lessons', '5 lessons', '2026-12-31', '2027-01-01', reviewedVersion.reviewed_terms, reviewedAmendment.reviewed_terms]) {
    expect(review).toContain(expected);
  }
  fireEvent.click(screen.getByRole('button', {name: /confirm withdrawal/i}));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledWith('/billing/trainer-bindings/agreements/agreement/withdraw',
    expect.objectContaining({request_id: expect.any(String), revision: 3, version: 2, comparison_version: 1, confirmed: true}),
    expect.objectContaining({_expectedUser: 'trainer', _expectedBarn: 'barn'}));
  await waitFor(() => expect(screen.getByRole('article')).toHaveTextContent(/Version 2: withdrawn/i));
  expect(screen.getByRole('article')).toHaveTextContent(/Version 1: accepted/i);
  expect(api.get.mock.calls.filter(([path]) => path === '/billing/trainer-bindings')).toHaveLength(2);
  expect(screen.queryByRole('button', {name: /^withdraw proposal$/i})).toBeNull();
});

test.each(['payer', 'delegate', 'switch off'])('%s cannot start withdrawal from a readable proposal', async (context) => {
  if (context === 'payer') mockUser = {...mockUser, id: 'payer', role: 'rider'};
  if (context === 'delegate') mockUser = {...mockUser, id: 'trainer_2'};
  const data = proposalWorkspace('pending', false);
  if (context === 'switch off') delete data.agreements[0].can_withdraw_proposal;
  api.get.mockResolvedValue({data});
  render(page());
  await screen.findByText('Agreement Winter coaching (2)');
  expect(screen.queryByRole('button', {name: /withdraw proposal/i})).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test('payer reloads the recorded withdrawal and no longer has an acceptance action for that version', async () => {
  mockUser = {...mockUser, id: 'payer', role: 'rider'};
  api.get.mockResolvedValueOnce({data: proposalWorkspace('pending', false)})
    .mockResolvedValue({data: proposalWorkspace('withdrawn', false)});
  render(page());
  await screen.findByText('Accept responsibility');
  fireEvent.click(screen.getByRole('button', {name: 'Reload agreements'}));
  await waitFor(() => expect(screen.getByRole('article')).toHaveTextContent(/Version 2: withdrawn/i));
  expect(screen.getByRole('article')).toHaveTextContent(/Version 1: accepted/i);
  expect(screen.queryByRole('button', {name: 'Accept responsibility'})).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test('after a competing payer acceptance the trainer rereads the winner without reporting a withdrawal', async () => {
  let winner = 'pending';
  api.get.mockImplementation(async () => ({data: proposalWorkspace(winner, winner === 'pending')}));
  api.post.mockImplementation(async () => {
    winner = 'accepted'; // The next workspace GET models the independent payer result.
    throw {response: {status: 409, data: {detail: 'Agreement changed; reload before withdrawing.'}}};
  });
  render(page());
  await screen.findByText('Agreement Winter coaching (2)');
  const action = screen.queryByRole('button', {name: /^withdraw proposal$/i});
  expect(action).not.toBeNull();
  fireEvent.click(action);
  fireEvent.click(screen.getByRole('button', {name: /confirm withdrawal/i}));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.getByRole('button', {name: 'Reload agreements'})).toBeEnabled());
  fireEvent.click(screen.getByRole('button', {name: 'Reload agreements'}));
  await waitFor(() => expect(screen.getByRole('article')).toHaveTextContent(/Version 2: accepted/i));
  expect(screen.getByRole('article')).not.toHaveTextContent(/Version 2: withdrawn/i);
  expect(screen.queryByRole('button', {name: /^withdraw proposal$/i})).toBeNull();
});

test('a lost withdrawal response is reconciled with its original receipt and a fresh workspace read', async () => {
  let command;
  let receiptRead = false;
  api.get.mockImplementation(async (url) => {
    if (command && url === `/billing/trainer-bindings/receipts/${command.request_id}`) {
      receiptRead = true;
      return {data: {state: 'complete', agreement_id: 'agreement', request_id: command.request_id, version: 2, comparison_version: 1}};
    }
    return {data: proposalWorkspace(receiptRead ? 'withdrawn' : 'pending', !receiptRead)};
  });
  api.post.mockImplementation(async (_url, body) => { command = body; throw new Error('Lost response'); });
  render(page());
  await screen.findByText('Agreement Winter coaching (2)');
  const action = screen.queryByRole('button', {name: /^withdraw proposal$/i});
  expect(action).not.toBeNull();
  fireEvent.click(action);
  fireEvent.click(screen.getByRole('button', {name: /confirm withdrawal/i}));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(receiptRead || Boolean(screen.queryByRole('button', {name: /check saved withdrawal/i}))).toBe(true));
  if (!receiptRead) fireEvent.click(screen.getByRole('button', {name: /check saved withdrawal/i}));
  await waitFor(() => expect(screen.getByRole('article')).toHaveTextContent(/Version 2: withdrawn/i));
  expect(api.get).toHaveBeenCalledWith(`/billing/trainer-bindings/receipts/${command.request_id}`,
    expect.objectContaining({_expectedUser: 'trainer', _expectedBarn: 'barn'}));
  expect(api.post).toHaveBeenCalledTimes(1);
});

test('the trainer sees which accepted renewal the pending amendment follows', async () => {
  const data = proposalWorkspace('pending', true);
  const row = data.agreements[0];
  const renewal = {...reviewedAmendment, status: 'accepted', effective_from: '2099-02-01', effective_through: '2099-02-28',
    reviewed_terms: 'The accepted renewal includes five lessons.'};
  row.current_version = 2;
  row.versions = [{...reviewedVersion, effective_through: null}, renewal, {...reviewedAmendment, version: 3, source_version: '3',
    effective_from: '2099-03-01', effective_through: null, reviewed_terms: 'The proposed next agreement includes seven lessons.',
    allowance_count: 7}];
  api.get.mockResolvedValue({data});
  render(page());
  fireEvent.click(await screen.findByRole('button', {name: /^withdraw proposal$/i}));
  const article = screen.getByRole('article');
  expect(article).toHaveTextContent(renewal.reviewed_terms);
  expect(article).toHaveTextContent(row.versions[2].reviewed_terms);
  const displayedRenewal = screen.getByText(/^Version 2: accepted/i).parentElement;
  expect(displayedRenewal).not.toHaveTextContent(/terms in effect today/i);
  expect(article.textContent).toMatch(/(?:compar\w*|follow\w*|predecessor)[^.]*version 2|version 2[^.]*?(?:compar\w*|follow\w*|predecessor)/i);
  expect(api.post).not.toHaveBeenCalled();
});

test('a payer response conflict automatically reads the winning withdrawal without another submission', async () => {
  mockUser = {...mockUser, id: 'payer', role: 'rider'};
  const root = '/billing/trainer-bindings';
  let conflict = false;
  api.get.mockImplementation(async () => ({data: proposalWorkspace(conflict ? 'withdrawn' : 'pending', false)}));
  api.post.mockImplementation(async () => {
    conflict = true;
    throw {response: {status: 409, data: {detail: 'This agreement version has already been answered'}}};
  });
  render(page());
  await screen.findByRole('button', {name: 'Accept responsibility'});
  fireEvent.click(screen.getByRole('checkbox', {name: /reviewed this exact version/i}));
  fireEvent.click(screen.getByRole('button', {name: 'Accept responsibility'}));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledWith(root + '/agreements/agreement/respond',
    {version: 2, accept: true, confirmed: true}, expect.objectContaining({_expectedUser: 'payer', _expectedBarn: 'barn'}));
  await waitFor(() => expect(screen.queryByText(/Version 2: withdrawn/i)).not.toBeNull());
  expect(screen.queryByRole('button', {name: 'Accept responsibility'})).toBeNull();
  expect(screen.queryByRole('button', {name: 'Decline'})).toBeNull();
  // The list is read on opening and once more after the conflict; the uses of an agreement they pay for are a read of their own.
  const lists = api.get.mock.calls.filter(([path]) => path === root);
  expect(lists).toHaveLength(2);
  expect(lists[1][1]).toEqual(expect.objectContaining({_expectedUser: 'payer', _expectedBarn: 'barn'}));
  expect(api.post).toHaveBeenCalledTimes(1);
});
