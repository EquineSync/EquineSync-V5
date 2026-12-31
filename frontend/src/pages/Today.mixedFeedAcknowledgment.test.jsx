import React from 'react';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=> 'barn'}}));
let mockQueueListener;
jest.mock('../lib/taskSync',()=>({enqueueComplete:jest.fn(async()=> 'queued'),enqueueSkip:jest.fn(),enqueueBulkComplete:jest.fn(async()=> 'queued'),getPendingForTask:()=>[],subscribeSyncState:(fn)=>{mockQueueListener=fn;fn([]);return()=>{};}}));
jest.mock('../hooks/useCareEditor',()=>()=>({locked:false,busy:false,pending:false,capture:()=>()=>true,recovery:{flush:jest.fn(),complete:jest.fn()}}));
jest.mock('../hooks/usePrivateAttachments',()=>()=>({ready:true,busy:false,files:[],reference:jest.fn()}));
jest.mock('../components/CareEditorStatus',()=>()=>null);
jest.mock('../components/CareWatch',()=>({__esModule:true,default:()=>null,restrictionText:()=>'no turnout'}));jest.mock('../components/PendingWrites',()=>()=>null);
jest.mock('../components/SyncConflictsCard',()=>()=>null);jest.mock('../components/ScheduleConflictsCard',()=>()=>null);jest.mock('../components/RehabReviewItems',()=>()=>null);
jest.mock('../components/OperationalResources',()=>()=>null);jest.mock('../components/today/SyncBadges',()=>({SyncHeaderBadge:()=>null,SyncDot:jest.requireActual('../components/today/SyncBadges').SyncDot}));
jest.mock('../components/today/LastSyncedBadge',()=>()=>null);
jest.mock('sonner',()=>({toast:Object.assign(jest.fn(),{success:jest.fn(),error:jest.fn()})}));
import {enqueueBulkComplete} from '../lib/taskSync';
import {api} from '../lib/api';
import Today from './Today';


const feed = id => ({
  id, category: 'feed', status: 'due', title: 'Feed ' + id, linked_horse_ids: ['horse'],
  template_id: 'template', scheduled_at: '2026-10-19T12:00:00Z',
});
const testName = 'mixed feed rows keep their provisional choices and count only the acknowledged issue';

test(testName, async () => {
  const a = feed('feed-a'), b = feed('feed-b');
  const skipped = { ...feed('prior'), category: 'custom', status: 'skipped', recorded_outcome: 'skipped' };
  const choices = [
    { task_id: a.id, outcome: 'partial', reason: 'Only half the ration eaten' },
    { task_id: b.id, outcome: 'issue', reason: 'Feed bucket cracked' },
  ];
  let board = { due_now: [a, b], completed_today: [skipped] };
  api.get.mockImplementation(async path => {
    if (path === '/tasks/today') return { data: { groups: board, counts: {} } };
    if (path === '/horses') return { data: [{ id: 'horse', name: 'Juniper' }] };
    if (path === '/horses/horse/feed') return { data: { horse_id: 'horse', meals: [] } };
    if (path === '/care/instruction-reviews/mine') return { data: { items: [] } };
    throw Object.assign(new Error(path), { response: { status: 404 } });
  });

  await act(async () => { render(<MemoryRouter><Today /></MemoryRouter>); });
  const group = await screen.findByTestId('group-completed_today');
  const header = within(group).getByRole('button', { name: /Recorded outcomes today/i });
  const count = () => Number(header.textContent.match(/(\d+) records?\b/i)[1]);
  const row = id => screen.getByTestId('task-row-' + id);
  expect(count()).toBe(1);
  fireEvent.click(header);
  expect(within(group).getByTestId('task-row-prior')).toHaveTextContent('Not completed');

  fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
  for (const choice of choices) {
    fireEvent.click(screen.getByTestId('bulk-toggle-' + choice.task_id));
    fireEvent.click(screen.getByTestId('bulk-outcome-choice-' + choice.outcome + '-' + choice.task_id));
    fireEvent.change(screen.getByTestId('bulk-outcome-reason-' + choice.task_id), { target: { value: choice.reason } });
  }
  const review = within(row(a.id)).getByRole('button', { name: 'I reviewed the current feed instructions' });
  await waitFor(() => expect(review).toBeEnabled());
  fireEvent.click(review);
  const submit = screen.getByTestId('bulk-complete-confirm');
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
  await waitFor(() => expect(enqueueBulkComplete).toHaveBeenCalledWith(choices, {
    shared_note: 'Recorded in bulk on Today', turnout_task_ids: [],
  }));

  const command = {
    id: 'bulk-feed-001', kind: 'bulk', action: 'complete', task_ids: choices.map(c => c.task_id),
    body: { client_completion_id: 'bulk-feed-001', items: choices.map(c => ({
      task_id: c.task_id, outcome: c.outcome, client_completion_id: 'device-' + c.task_id,
      completed_at: '2026-10-19T12:02:00Z', payload_actual: { reason: c.reason },
    })) },
  };
  await act(async () => mockQueueListener([{ ...command, state: 'queued' }]));
  const queued = choices.map(c => {
    const element = row(c.task_id);
    return {
      queued: Boolean(within(element).queryByTitle('Queued')), inRecorded: group.contains(element),
      words: element.textContent, recordedLabel: Boolean(within(element).queryByTestId('task-recorded-' + c.task_id)),
    };
  });
  const queuedCount = count();
  let queuedFailure;
  try {
    expect(queuedCount).toBe(1);
    for (const phase of queued) expect(phase).toMatchObject({ queued: true, inRecorded: false, recordedLabel: false });
    expect(queued[0].words).toMatch(/partial|partly done/i);
    expect(queued[1].words).toMatch(/issue/i);
  } catch (error) {
    queuedFailure = error;
  }

  expect(within(group).getByTestId('task-row-prior')).toHaveTextContent('Not completed');

  const accepted = (task, status, outcome, id) => ({
    ...task, status, recorded_outcome: outcome,
    recorded: { completion_id: id, can_correct: true, corrected_by: 'correction', outcome },
  });
  board = {
    due_now: [accepted(a, 'in_progress', 'partial', 'server-partial-A')],
    completed_today: [{ ...skipped, title: 'Prior skip from fresh board' }, accepted(b, 'completed', 'issue', 'server-issue-B')],
  };
  // The successful bulk command carries no server completion IDs. Those come from the fresh board.
  await act(async () => mockQueueListener([{ ...command, state: 'synced', result: { duplicate: false } }]));
  await within(group).findByText('Prior skip from fresh board');
  const acknowledgedCount = count();
  expect(acknowledgedCount).toBe(2);
  expect(within(group).getByTestId('task-row-prior')).toHaveTextContent('Not completed');
  expect(group).not.toContainElement(row(a.id));
  expect(row(a.id)).toHaveTextContent('Partly done so far');
  expect(within(group).getByTestId('task-row-' + b.id)).toHaveTextContent('Recorded as an issue');
  for (const id of [a.id, b.id]) expect(within(row(id)).queryByTitle('Queued')).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  expect(enqueueBulkComplete).toHaveBeenCalledTimes(1);
  console.info('Mixed feed recorded counts', { queued: queuedCount, acknowledged: acknowledgedCount });
  if (queuedFailure) throw queuedFailure;
});
