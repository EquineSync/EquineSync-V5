import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

jest.mock('../lib/api', () => ({ api: { get: jest.fn() } }));
let mockCurrent = true;
jest.mock('../hooks/useOperationalRecovery', () => {
  const scope = { capture: () => () => mockCurrent, requestConfig: { _expectedUser: 'owner', _expectedBarn: 'barn' }, locked: false };
  return { useOperationalContext: () => scope };
});

const { api } = require('../lib/api');
const { default: HorseGroupLessons, horsesLine, readLessons } = require('./HorseGroupLessons');

const lesson = (changes = {}) => ({ date: '2027-03-06', start_time: '2027-03-06T15:00:00+00:00', duration_min: 45,
  trainer_name: 'Pat L.', past: false, together: [], planned_with: ['Bram'], horses_not_chosen: 0, riders_booked: 2, ...changes });
const answer = (lessons, next_before = null) => ({ data: { horse_id: 'h1', barn_timezone: 'UTC', lessons, next_before } });
const failure = (status) => Object.assign(new Error('failed'), { response: status ? { status } : undefined });

beforeEach(() => { jest.clearAllMocks(); mockCurrent = true; });

test('the owner reads each group lesson with the other horses and a rider count, and never a rider', async () => {
  api.get.mockResolvedValueOnce(answer([
    lesson({ planned_with: ['Bram', 'Ash'], horses_not_chosen: 1, riders_booked: 3 }),
    lesson({ date: '2027-02-27', start_time: '2027-02-27T15:00:00+00:00', past: true, together: ['Bram'], planned_with: [] }),
  ]));
  render(<HorseGroupLessons horseId="h 1" />);
  const list = await screen.findByRole('list', { name: 'Group lessons for this horse' });
  expect(screen.getByRole('heading', { name: 'Group Lessons' })).toBeVisible();
  const [planned, past] = within(list).getAllByRole('listitem');
  expect(planned).toHaveTextContent('Planned with Bram and Ash.');
  expect(planned).toHaveTextContent('1 horse not chosen yet.');
  expect(planned).toHaveTextContent('3 riders booked.');
  expect(planned).toHaveTextContent('Pat L.');
  expect(past).toHaveTextContent('In a group lesson with Bram.');
  expect(past).toHaveTextContent('2 riders booked.');
  expect(api.get).toHaveBeenCalledWith('/horses/h%201/group-lessons', { _expectedUser: 'owner', _expectedBarn: 'barn', params: undefined });
});

test.each([
  ['a planned lesson', {}, 'Planned with Bram.'],
  ['a past lesson both horses attended', { past: true, together: ['Bram'], planned_with: [] }, 'In a group lesson with Bram.'],
  ['a past lesson nobody recorded', { past: true }, 'Planned with Bram. The barn hasn’t recorded who took part.'],
  ['a past lesson recorded for one other horse only', { past: true, together: ['Bram'], planned_with: ['Ash'] },
    'In a group lesson with Bram. Also planned: Ash. The barn hasn’t recorded whether they took part.'],
  ['a lesson with no other horse', { planned_with: [] }, null],
])('%s says which horses were together', (_name, changes, words) => {
  expect(horsesLine(lesson(changes))).toBe(words);
});

test('a lesson with no other horse and none to choose says so', async () => {
  api.get.mockResolvedValueOnce(answer([lesson({ planned_with: [], riders_booked: 1 })]));
  render(<HorseGroupLessons horseId="h1" />);
  expect(await screen.findByText('No other horses in this lesson.')).toBeVisible();
  expect(screen.getByText('1 rider booked.')).toBeVisible();
});

test.each([[404], [403]])('a %s answer, the switch off or not the owner side, shows nothing', async (status) => {
  api.get.mockRejectedValueOnce(failure(status));
  const { container } = render(<HorseGroupLessons horseId="h1" />);
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test('a horse with no group lessons shows nothing', async () => {
  api.get.mockResolvedValueOnce(answer([]));
  const { container } = render(<HorseGroupLessons horseId="h1" />);
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test.each([[500], [undefined]])('a read that fails (%s) is said, never hidden, and Try Again reads again', async (status) => {
  api.get.mockRejectedValueOnce(failure(status));
  render(<HorseGroupLessons horseId="h1" />);
  expect(await screen.findByRole('alert')).toHaveTextContent('This horse’s group lessons couldn’t be loaded.');
  api.get.mockResolvedValueOnce(answer([lesson()]));
  await userEvent.click(screen.getByRole('button', { name: 'Try Again' }));
  expect(await screen.findByText('Planned with Bram.')).toBeVisible();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(2);
});

test.each([
  ['no list', { lessons: 'none' }],
  ['a horse name that is not text', { lessons: [lesson({ planned_with: [7] })] }],
  ['a blank horse name', { lessons: [lesson({ together: [' '], past: true })] }],
  ['a count that is not a whole number', { lessons: [lesson({ horses_not_chosen: 0.5 })] }],
  ['no rider booked', { lessons: [lesson({ riders_booked: 0 })] }],
  ['no date', { lessons: [lesson({ date: null })] }],
  ['a cursor that is not text', { lessons: [lesson()], next_before: 4 }],
])('an answer with %s shows none of it, and says the read failed', async (_name, changes) => {
  expect(() => readLessons({ lessons: [], next_before: null, ...changes })).toThrow();
  api.get.mockResolvedValueOnce({ data: { horse_id: 'h1', barn_timezone: 'UTC', lessons: [], next_before: null, ...changes } });
  render(<HorseGroupLessons horseId="h1" />);
  expect(await screen.findByRole('alert')).toHaveTextContent('couldn’t be loaded');
  expect(screen.queryByRole('list')).toBeNull();
});

test('Show Older reads the next page after the last one shown and adds it below', async () => {
  api.get.mockResolvedValueOnce(answer([lesson()], '2027-03-06T15:00:00+00:00|l9'));
  render(<HorseGroupLessons horseId="h1" />);
  await screen.findByText('Planned with Bram.');
  api.get.mockResolvedValueOnce(answer([lesson({ date: '2027-01-02', start_time: '2027-01-02T15:00:00+00:00', planned_with: ['Ash'] })]));
  await userEvent.click(screen.getByRole('button', { name: 'Show Older' }));
  await waitFor(() => expect(screen.getAllByRole('listitem')).toHaveLength(2));
  expect(screen.getAllByRole('listitem')[1]).toHaveTextContent('Planned with Ash.');
  expect(api.get.mock.calls[1][1]).toMatchObject({ params: { before: '2027-03-06T15:00:00+00:00|l9' } });
  expect(screen.queryByRole('button', { name: 'Show Older' })).toBeNull();
});

test('an older page that fails keeps the lessons shown and offers Try Again', async () => {
  api.get.mockResolvedValueOnce(answer([lesson()], 'cursor-1'));
  render(<HorseGroupLessons horseId="h1" />);
  await screen.findByText('Planned with Bram.');
  api.get.mockRejectedValueOnce(failure(500));
  await userEvent.click(screen.getByRole('button', { name: 'Show Older' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Older lessons couldn’t be loaded. The ones above are unchanged.');
  expect(screen.getByText('Planned with Bram.')).toBeVisible();
  api.get.mockResolvedValueOnce(answer([lesson({ planned_with: ['Ash'] })]));
  await userEvent.click(screen.getByRole('button', { name: 'Try Again' }));
  expect(await screen.findByText('Planned with Ash.')).toBeVisible();
  expect(api.get.mock.calls[2][1]).toMatchObject({ params: { before: 'cursor-1' } });
});

test('an answer that lands after the reader changed is not shown', async () => {
  let land;
  api.get.mockReturnValueOnce(new Promise((resolve) => { land = resolve; }));
  render(<HorseGroupLessons horseId="h1" />);
  mockCurrent = false;
  land(answer([lesson()]));
  await waitFor(() => expect(screen.getByText('Loading group lessons…')).toBeVisible());
  expect(screen.queryByText('Planned with Bram.')).toBeNull();
});
