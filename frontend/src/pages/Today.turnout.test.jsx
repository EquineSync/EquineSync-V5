import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
let mockQueueListener;
jest.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: { id: 'worker', barn_id: 'barn', role: 'groom' } }) }));
jest.mock('../lib/api', () => ({ api: { get: jest.fn() }, activeBarn: { get: () => 'barn' } }));
jest.mock('../lib/taskSync', () => ({ enqueueComplete: jest.fn(), enqueueSkip: jest.fn(), enqueueBulkComplete: jest.fn(), getPendingForTask: jest.fn(() => []), subscribeSyncState: fn => { mockQueueListener = fn; fn([]); return () => {}; } }));
jest.mock('sonner', () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock('../components/CareWatch', () => () => null);
jest.mock('../components/PendingWrites', () => () => null);
jest.mock('../components/SyncConflictsCard', () => () => null);
jest.mock('../components/ScheduleConflictsCard', () => () => null);
jest.mock('../components/today/SyncBadges', () => ({ SyncHeaderBadge: () => null }));
jest.mock('../components/today/LastSyncedBadge', () => () => null);
// The group is mocked only to isolate existing turnout/queue assertions.
// Its explicit Review button models the new local feed-review handshake;
// actual current reads and denial paths are exercised by Today.feedReviewGate.
jest.mock('../components/today/TodayGroup', () => ({ __esModule: true, default: ({ groupKey, items, onComplete, onSkip, onSelectToggle, bulkMode, onBulkChoice, syncStateForTask, onFeedReviewChange }) => <div>{items.map(task => <div key={task.id} data-testid={`${groupKey}:${task.id}:${task.status}`} data-outcome={task.pendingFeedOutcome || task.recorded_outcome}><span>{task.id} {syncStateForTask(task.id)}</span>{task.category === 'feed' && <button onClick={() => onFeedReviewChange(task.id, { binding: require('../hooks/useFeedInstructionReview').feedInstructionBinding(task, {id:'worker',barn_id:'barn',role:'groom'}, 'barn'), ready: true })}>Review {task.id}</button>}{bulkMode ? <><button onClick={() => onSelectToggle(task.id)}>Select {task.id}</button><button onClick={() => onBulkChoice(task.id, { outcome: 'done', reason: '', minutes: '', surface: '' })}>Done {task.id}</button><button onClick={() => onBulkChoice(task.id, { outcome: 'skipped', reason: 'Field flooded', minutes: '', surface: '' })}>Not done {task.id}</button><button onClick={() => onBulkChoice(task.id, { outcome: 'issue', reason: 'Bucket cracked', minutes: '', surface: '' })}>Issue {task.id}</button></> : <><button onClick={() => onComplete(task)}>Complete {task.id}</button><button onClick={() => onSkip(task, { reason: 'Field flooded' })}>Skip {task.id}</button><button onClick={() => onSkip(task)}>Skip unexplained {task.id}</button></>}</div>)}</div> }));
import { api } from '../lib/api';
import { enqueueComplete, enqueueSkip, enqueueBulkComplete, getPendingForTask } from '../lib/taskSync';
import { toast } from 'sonner';
import Today from './Today';
let tasks;
beforeEach(() => {
  jest.clearAllMocks(); getPendingForTask.mockReturnValue([]);
  tasks = [{ id: 'turnout', title: 'Turnout', category: 'turnout_out', status: 'due' }, { id: 'feed', title: 'Feed', category: 'feed', status: 'due' }];
  api.get.mockImplementation(url => Promise.resolve({ data: url === '/horses' ? [] : { groups: { due_now: tasks }, counts: {} } }));
});
const mount = () => render(<MemoryRouter initialEntries={['/today']}><Today /></MemoryRouter>);
async function checkFeedConfirmation(outcome, bulk) {
  const command = bulk
    ? { kind: 'bulk', action: 'complete', task_ids: ['turnout', 'feed'], body: { items: enqueueBulkComplete.mock.calls[0][0] } }
    : { kind: 'single', action: 'complete', task_id: 'feed', body: { outcome } };
  await act(async () => mockQueueListener([{ ...command, state: 'queued' }]));
  expect(await screen.findByTestId('pending_feed:feed:due')).toHaveAttribute('data-outcome', outcome);
  expect(screen.queryByTestId('completed_today:feed:completed')).toBeNull();
  expect(screen.getByTestId('due_now:turnout:due')).toBeInTheDocument();
  const fresh = { due_now: [tasks[0]], completed_today: [{ ...tasks[1], status: 'completed', recorded_outcome: outcome }] };
  api.get.mockImplementation(url => Promise.resolve({ data: url === '/horses' ? [] : { groups: fresh, counts: {} } }));
  await act(async () => mockQueueListener([{ ...command, state: 'synced' }]));
  expect(await screen.findByTestId('completed_today:feed:completed')).toHaveAttribute('data-outcome', outcome);
  expect(screen.queryByTestId('pending_feed:feed:due')).toBeNull();
}
test('Today keeps turnout due and feed provisional until the fresh board confirms it', async () => {
  mount(); fireEvent.click(await screen.findByRole('button', { name: 'Complete turnout' }));
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledWith('turnout', { outcome: 'done', turnout: true }));
  expect(screen.getByTestId('due_now:turnout:due')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Review feed' }));
  fireEvent.click(screen.getByRole('button', { name: 'Complete feed' }));
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledWith('feed', { outcome: 'done' }));
  await checkFeedConfirmation('done', false);
  expect(enqueueComplete).toHaveBeenCalledWith('feed', { outcome: 'done' });
});
test('a held turnout stays visible and another click does not make another command', async () => {
  mount(); await screen.findByRole('button', { name: 'Complete turnout' });
  getPendingForTask.mockReturnValue([{ id: 'original', state: 'held' }]);
  await act(async () => mockQueueListener([{ task_id: 'turnout', kind: 'single', state: 'held' }]));
  expect(screen.getByText('turnout held')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Complete turnout' }));
  await act(async () => {}); expect(enqueueComplete).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Skip turnout' }));
  await act(async () => {}); expect(enqueueSkip).not.toHaveBeenCalled();
});
test('one mixed bulk confirmation identifies turnout and holds the feed outside recorded outcomes', async () => {
  mount(); await screen.findByRole('button', { name: 'Complete turnout' });
  fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
  fireEvent.click(screen.getByRole('button', { name: 'Select turnout' })); fireEvent.click(screen.getByRole('button', { name: 'Select feed' }));
  fireEvent.click(screen.getByRole('button', { name: 'Review feed' }));
  fireEvent.click(screen.getByRole('button', { name: 'Done turnout' })); fireEvent.click(screen.getByRole('button', { name: 'Done feed' }));
  fireEvent.click(screen.getByTestId('bulk-complete-confirm'));
  await waitFor(() => expect(enqueueBulkComplete).toHaveBeenCalledWith([{ task_id: 'turnout', outcome: 'done', reason: '' }, { task_id: 'feed', outcome: 'done', reason: '' }], { shared_note: 'Recorded in bulk on Today', turnout_task_ids: ['turnout'] }));
  expect(screen.getByTestId('due_now:turnout:due')).toBeInTheDocument();
  await checkFeedConfirmation('done', true);
});
test('FF-21-R005: each bulk row sends its own outcome and reason; a feed issue needs no feed review and shows as recorded after acknowledgment', async () => {
  mount(); await screen.findByRole('button', { name: 'Complete turnout' });
  fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
  fireEvent.click(screen.getByRole('button', { name: 'Select turnout' })); fireEvent.click(screen.getByRole('button', { name: 'Select feed' }));
  fireEvent.click(screen.getByRole('button', { name: 'Not done turnout' })); fireEvent.click(screen.getByRole('button', { name: 'Issue feed' }));
  fireEvent.click(screen.getByTestId('bulk-complete-confirm'));
  await waitFor(() => expect(enqueueBulkComplete).toHaveBeenCalledWith([{ task_id: 'turnout', outcome: 'skipped', reason: 'Field flooded' }, { task_id: 'feed', outcome: 'issue', reason: 'Bucket cracked' }], { shared_note: 'Recorded in bulk on Today', turnout_task_ids: ['turnout'] }));
  expect(screen.getByTestId('due_now:turnout:due')).toBeInTheDocument();
  await checkFeedConfirmation('issue', true);
});
test('FF-21-R005: a selected row with no outcome stops the whole bulk send', async () => {
  mount(); await screen.findByRole('button', { name: 'Complete turnout' });
  fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
  fireEvent.click(screen.getByRole('button', { name: 'Select turnout' })); fireEvent.click(screen.getByRole('button', { name: 'Select feed' }));
  fireEvent.click(screen.getByRole('button', { name: 'Review feed' })); fireEvent.click(screen.getByRole('button', { name: 'Done feed' }));
  expect(screen.getByTestId('bulk-complete-confirm')).toBeDisabled();
  fireEvent.click(screen.getByTestId('bulk-complete-confirm'));
  await act(async () => {}); expect(enqueueBulkComplete).not.toHaveBeenCalled();
});

test('FF-21-R004: a skip with no reason of the worker\'s own is refused; Today writes none for them', async () => {
  mount(); fireEvent.click(await screen.findByRole('button', { name: 'Skip unexplained feed' }));
  await act(async () => {}); expect(enqueueSkip).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith('Say why this task was not done.');
  fireEvent.click(screen.getByRole('button', { name: 'Skip feed' }));
  await waitFor(() => expect(enqueueSkip).toHaveBeenCalledWith('feed', { refused: false, reason: 'Field flooded' }));
  expect(toast).toHaveBeenCalledWith('Feed: recorded as Not Done, saved for synchronization', expect.anything());
});
