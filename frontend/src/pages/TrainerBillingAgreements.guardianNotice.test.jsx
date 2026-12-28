// Turning 18 (#1672): before accepting a trainer agreement, an adult rider with an active guardian link at this barn
// is told that accepting affirms their financial independence, in the words approved on 27 December 2026, with the
// version's start date; with no start date there is no note. The server says when the line applies (GET
// /billing/guardian-access-notice); a failed read hides it.
import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import TrainerBillingAgreements from './TrainerBillingAgreements';
import { api } from '../lib/api';
jest.mock('../lib/api', () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
let mockUser;
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock('../hooks/useProtectedDraft', () => ({ __esModule: true, default: () => ({ status: 'ready', ready: true, preserve: jest.fn(async () => true), complete: jest.fn(async () => true) }) }));
const lineFor = (date) => `If you accept, you affirm financial independence from your parent/guardian, and you will be responsible for paying this yourself as of ${date}. A parent/guardian who pays nothing for you here will no longer oversee your account at this barn.`;
const LINE = lineFor('2026-10-14');
const NOTICE = '/billing/guardian-access-notice';
const version = { version: 1, status: 'pending', payer_user_id: 'payer', source_reference: 'source-123', source_version: 'v1', price_cents: 30000, pricing_disclosure: { hash: 'quote-hash', quote: { buyer_price_cents: 32100 } }, currency: 'USD', cadence: 'monthly', allowance_count: 2, allowance_unit: 'lessons', allowance_period: 'weekly', effective_from: '2026-10-14', reviewed_terms: 'Two private lessons each week.' };
const workspace = (payer = 'payer', extra = {}) => ({ programs: [], payers: [], beneficiaries: [], can_review: false, agreements: [{ id: 'agreement', status: 'active', program_name: 'Trainer program', versions: [{ ...version, payer_user_id: payer, ...extra }] }] });
const page = () => <MemoryRouter initialEntries={['/billing/trainer-agreements']}><TrainerBillingAgreements /></MemoryRouter>;
const serve = (notice, payer = 'payer', extra = {}) => api.get.mockImplementation(async (url) => {
  if (url === NOTICE) return notice();
  return { data: workspace(payer, extra) };
});

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: 'payer', barn_id: 'barn', role: 'rider', minor_status: 'adult' };
  api.post.mockResolvedValue({ data: { status: 'accepted' } });
});

test('the rider is told before accepting when the server says the line is true here', async () => {
  serve(async () => ({ data: { show: true } }));
  render(page());
  expect(await screen.findByText(LINE)).toBeInTheDocument();
  expect(screen.getByText('Accept responsibility')).toBeInTheDocument();
});

test("the line is not shown when the server says it isn't true here", async () => {
  serve(async () => ({ data: { show: false } }));
  render(page());
  await screen.findByText('Accept responsibility');
  await waitFor(() => expect(api.get.mock.calls.map(([path]) => path)).toContain(NOTICE));
  expect(screen.queryByText(LINE)).not.toBeInTheDocument();
});

test('a failed read hides the line and the rider can still accept', async () => {
  serve(async () => { throw { response: { status: 503 } }; });
  render(page());
  await screen.findByText('Accept responsibility');
  await waitFor(() => expect(api.get.mock.calls.map(([path]) => path)).toContain(NOTICE));
  expect(screen.queryByText(LINE)).not.toBeInTheDocument();
  fireEvent.click(screen.getByLabelText(/I reviewed this exact version/));
  fireEvent.click(screen.getByText('Accept responsibility'));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith('/billing/trainer-bindings/agreements/agreement/respond',
    { version: 1, accept: true, confirmed: true }, expect.anything()));
});

test('with no start date, no note is shown and the rider can still accept', async () => {
  let answered;
  const told = new Promise((resolve) => { answered = resolve; });
  serve(async () => { answered(); return { data: { show: true } }; }, 'payer', { effective_from: null });
  render(page());
  await screen.findByText('Accept responsibility');
  // The notice is read after the agreements render: wait for its answer to settle before looking for the note.
  await told;
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  expect(screen.queryAllByRole("note").filter((note) => !note.textContent.trim() || note.textContent.includes("If you accept"))).toHaveLength(0);
  fireEvent.click(screen.getByLabelText(/I reviewed this exact version/));
  fireEvent.click(screen.getByText('Accept responsibility'));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith('/billing/trainer-bindings/agreements/agreement/respond',
    { version: 1, accept: true, confirmed: true }, expect.anything()));
});

test('with no version waiting on this payer, the line is not asked for', async () => {
  serve(async () => ({ data: { show: true } }), 'someone-else');
  render(page());
  await screen.findByText('Recorded Agreements');
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain(NOTICE);
  expect(screen.queryByText(LINE)).not.toBeInTheDocument();
});

test('the read names the agreement and the version waiting on this payer', async () => {
  serve(async () => ({ data: { show: true } }));
  render(page());
  expect(await screen.findByText(LINE)).toBeInTheDocument();
  const asked = api.get.mock.calls.filter(([path]) => path === NOTICE).map(([, config]) => config.params);
  expect(asked).toEqual([{ agreement_id: 'agreement', version: 1 }]);
});

test('with an accepted version and a pending one, the line shows only under the pending one, with its date', async () => {
  const accepted = { ...version, version: 1, status: 'accepted', effective_from: '2026-09-01' };
  const pending = { ...version, version: 2, status: 'pending', effective_from: '2026-10-14' };
  api.get.mockImplementation(async (url, config) => {
    if (url === NOTICE) return { data: { show: config?.params?.version === 2 } };
    return { data: { ...workspace(), agreements: [{ id: 'agreement', status: 'active', program_name: 'Trainer program',
      current_version: 1, versions: [accepted, pending] }] } };
  });
  render(page());
  expect(await screen.findByText(lineFor('2026-10-14'))).toBeInTheDocument();
  expect(screen.queryByText(lineFor('2026-09-01'))).not.toBeInTheDocument();
  expect(screen.getAllByText(/If you accept, you affirm financial independence/)).toHaveLength(1);
});

test('each version waiting on this payer reads its own answer, with its own date', async () => {
  // Two agreements, each with a version waiting on this payer; the server answers true only for the second.
  const first = { id: 'a1', status: 'active', program_name: 'Trainer program', versions: [{ ...version, effective_from: '2026-10-14' }] };
  const second = { id: 'a2', status: 'active', program_name: 'Second program', versions: [{ ...version, effective_from: '2026-12-01' }] };
  api.get.mockImplementation(async (url, config) => {
    if (url === NOTICE) return { data: { show: config?.params?.agreement_id === 'a2' } };
    return { data: { ...workspace(), agreements: [first, second] } };
  });
  render(page());
  expect(await screen.findByText(lineFor('2026-12-01'))).toBeInTheDocument();
  expect(screen.queryByText(lineFor('2026-10-14'))).not.toBeInTheDocument();
  expect(screen.getAllByText(/If you accept, you affirm financial independence/)).toHaveLength(1);
});

test('a notice read that never answers does not hold back the agreement or its Accept', async () => {
  // Trainer Agreements doesn't wait on the read at all: the version and Accept show without any time passing.
  jest.useFakeTimers();
  try {
    serve(() => new Promise(() => {}));
    render(page());
    expect(await screen.findByText('Accept responsibility', {}, { timeout: 1000 })).toBeInTheDocument();
    expect(screen.queryByText(LINE)).not.toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});
