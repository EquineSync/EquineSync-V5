// Owner transparency T4 follow-up (a): an offline skip carries when it was recorded on the device, as a completion does.
jest.mock('./writeQueue',()=>({enqueue:jest.fn(async()=>'queued'),subscribe:()=>()=>{},newClientWriteId:()=>'ccid-1'}));
import * as wq from './writeQueue';
import {enqueueComplete,enqueueSkip} from './taskSync';

beforeEach(()=>jest.clearAllMocks());

test('a skip queued offline carries the device time it was recorded at',async()=>{
  jest.useFakeTimers().setSystemTime(new Date('2026-10-31T21:00:00Z'));  // before the release instant, offline
  try{
    await enqueueSkip('task-1',{reason:'Away at a show',notes:'Typed in the barn'});
  }finally{jest.useRealTimers();}
  const [kind,request]=wq.enqueue.mock.calls[0];
  expect(kind).toBe('task_skip');
  expect(request.body.completed_at).toBe('2026-10-31T21:00:00.000Z');  // still this time when it syncs later
  expect(request.body.notes).toBe('Typed in the barn');
});

test('a skip and a completion carry the same kind of device time',async()=>{
  await enqueueSkip('task-1',{completed_at:'2026-10-31T20:00:00Z'});
  await enqueueComplete('task-2',{completed_at:'2026-10-31T20:00:00Z'});
  expect(wq.enqueue.mock.calls.map(([,r])=>r.body.completed_at)).toEqual(['2026-10-31T20:00:00Z','2026-10-31T20:00:00Z']);
});
