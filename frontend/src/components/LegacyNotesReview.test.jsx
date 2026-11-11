// Owner transparency T5: barn management reviews the notes written before owners could read them.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
let mockActor={id:'mgr',role:'barn_manager',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import LegacyNotesReview from './LegacyNotesReview';

const list=(items,extra={})=>({data:{items,total:items.length,truncated:false,releases_automatically_on:'2026-11-15T00:00:00+00:00',...extra}});
const check={kind:'check',id:'c1',horses:[{id:'h1',name:'Comet'}],at:'2026-10-30T09:00:00+00:00',texts:{Notes:'Older check note'},movable:false};
const event={kind:'event',id:'e1',horses:[{id:'h1',name:'Comet'},{id:'h2',name:'Juno'}],at:'2026-10-29T09:00:00+00:00',texts:{notes:'Older task note'},movable:true};
const err=(status,detail)=>Object.assign(new Error('x'),{response:{status,data:{detail}}});
beforeEach(()=>jest.clearAllMocks());

test('hidden where the server does not offer it, or nothing is left',async()=>{
  for(const answer of [()=>api.get.mockRejectedValueOnce(err(404)),()=>api.get.mockRejectedValueOnce(err(403)),()=>api.get.mockResolvedValueOnce(list([]))]){
    answer();
    const {container,unmount}=render(<LegacyNotesReview/>);
    await waitFor(()=>expect(api.get).toHaveBeenCalled());
    await waitFor(()=>expect(container).toBeEmptyDOMElement());
    unmount();jest.clearAllMocks();
  }
});

test('lists the notes; a check note is released, only a task note can be moved',async()=>{
  api.get.mockResolvedValue(list([event,check]));
  render(<LegacyNotesReview/>);
  expect(await screen.findByTestId('legacy-note-check-c1')).toHaveTextContent('Older check note');
  expect(screen.getByTestId('legacy-note-event-e1')).toHaveTextContent('Comet, Juno');
  expect(screen.queryByTestId('legacy-note-move-c1')).toBeNull();
  expect(screen.getByTestId('legacy-note-move-e1')).toBeInTheDocument();
  expect(screen.getByTestId('legacy-notes-review')).toHaveTextContent('Anything left is released on');
  api.post.mockResolvedValueOnce({data:{state:'released'}});
  fireEvent.click(screen.getByTestId('legacy-note-release-c1'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/care/legacy-notes/check/c1/release',expect.objectContaining({request_id:expect.stringMatching(/^legacy-/)})));
  api.post.mockResolvedValueOnce({data:{state:'moved'}});
  fireEvent.click(await screen.findByTestId('legacy-note-move-e1'));
  expect(api.post).toHaveBeenCalledTimes(1);  // a move asks first: it cannot be undone
  fireEvent.click(screen.getByTestId('legacy-note-move-confirm-e1'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/care/legacy-notes/event/e1/move',expect.anything()));
  expect(await screen.findByTestId('legacy-notes-message')).toHaveTextContent('the owner will not see it');
});

test('release all asks first and sends the count it showed; a changed list says so',async()=>{
  api.get.mockResolvedValue(list([event,check]));
  render(<LegacyNotesReview/>);
  fireEvent.click(await screen.findByTestId('legacy-notes-release-all'));
  expect(api.post).not.toHaveBeenCalled();  // nothing until confirmed
  api.post.mockRejectedValueOnce(err(409,{code:'legacy_note_count_changed',message:'The list changed: 3 notes now, not 2. Refresh and confirm again.'}));
  fireEvent.click(screen.getByTestId('legacy-notes-release-all-confirm'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/care/legacy-notes/release-all',expect.objectContaining({expected_count:2,ids:['e1','c1']})));
  expect(await screen.findByTestId('legacy-notes-message')).toHaveTextContent('The list changed');
});


test('a move that did not finish is shown apart, finished or sent back',async()=>{
  const stale={...event,id:'e9',move_started:{by:'First Manager',at:'2026-10-31T08:00:00+00:00'}};
  api.get.mockResolvedValue(list([],{stale_moves:[stale]}));
  render(<LegacyNotesReview/>);
  expect(await screen.findByTestId('legacy-stale-e9')).toHaveTextContent('by First Manager');
  expect(screen.queryByTestId('legacy-notes-release-all')).toBeNull();  // nothing else to review
  api.post.mockResolvedValueOnce({data:{state:'moved'}});
  fireEvent.click(screen.getByTestId('legacy-stale-resume-e9'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/care/legacy-notes/event/e9/resume-move',expect.objectContaining({request_id:expect.any(String)})));
  api.post.mockResolvedValueOnce({data:{state:'under_review'}});
  fireEvent.click(await screen.findByTestId('legacy-stale-back-e9'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/care/legacy-notes/event/e9/release-claim',expect.anything()));
});
