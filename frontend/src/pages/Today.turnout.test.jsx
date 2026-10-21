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
jest.mock('../components/today/TodayGroup', () => ({ __esModule: true, default: ({ groupKey, items, onComplete, onSkip, onSelectToggle, bulkMode, syncStateForTask, onFeedReviewChange }) => <div>{items.map(task => <div key={task.id} data-testid={`${groupKey}:${task.id}:${task.status}`}><span>{task.id} {syncStateForTask(task.id)}</span>{task.category === 'feed' && <button onClick={() => onFeedReviewChange(task.id, { binding: require('../hooks/useFeedInstructionReview').feedInstructionBinding(task, {id:'worker',barn_id:'barn',role:'groom'}, 'barn'), ready: true })}>Review {task.id}</button>}{bulkMode ? <button onClick={() => onSelectToggle(task.id)}>Select {task.id}</button> : <><button onClick={() => onComplete(task)}>Complete {task.id}</button><button onClick={() => onSkip(task)}>Skip {task.id}</button></>}</div>)}</div> }));
import { api } from '../lib/api';
import { enqueueComplete, enqueueSkip, enqueueBulkComplete, getPendingForTask } from '../lib/taskSync';
import Today from './Today';
let tasks;
beforeEach(() => {
  jest.clearAllMocks(); getPendingForTask.mockReturnValue([]);
  tasks = [{ id: 'turnout', title: 'Turnout', category: 'turnout_out', status: 'due' }, { id: 'feed', title: 'Feed', category: 'feed', status: 'due' }];
  api.get.mockImplementation(url => Promise.resolve({ data: url === '/horses' ? [] : { groups: { due_now: tasks }, counts: {} } }));
});
const mount = () => render(<MemoryRouter initialEntries={['/today']}><Today /></MemoryRouter>);
test('Today preserves server truth for turnout while retaining the existing non-turnout optimistic flow', async () => {
  mount(); fireEvent.click(await screen.findByRole('button', { name: 'Complete turnout' }));
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledWith('turnout', { outcome: 'done', turnout: true }));
  expect(screen.getByTestId('due_now:turnout:due')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Review feed' }));
  fireEvent.click(screen.getByRole('button', { name: 'Complete feed' }));
  await screen.findByTestId('completed_today:feed:completed');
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
test('one mixed bulk confirmation identifies turnout rows and only other tasks become optimistic', async () => {
  mount(); await screen.findByRole('button', { name: 'Complete turnout' });
  fireEvent.click(screen.getByTestId('bulk-mode-toggle'));
  fireEvent.click(screen.getByRole('button', { name: 'Select turnout' })); fireEvent.click(screen.getByRole('button', { name: 'Select feed' }));
  fireEvent.click(screen.getByRole('button', { name: 'Review feed' }));
  fireEvent.click(screen.getByTestId('bulk-complete-confirm'));
  await waitFor(() => expect(enqueueBulkComplete).toHaveBeenCalledWith(['turnout', 'feed'], { shared_note: 'Bulk completed via Today view', turnout_task_ids: ['turnout'] }));
  expect(screen.getByTestId('due_now:turnout:due')).toBeInTheDocument();
  expect(await screen.findByTestId('completed_today:feed:completed')).toBeInTheDocument();
});
