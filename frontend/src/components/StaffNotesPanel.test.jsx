// Owner transparency T3: staff notes live outside care notes and only barn staff see them.
import React from 'react';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
let mockActor={id:'groom-1',role:'groom',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn(),patch:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import StaffNotesPanel from './StaffNotesPanel';

const note=(over={})=>({id:'n1',text:'Kicks when girthed fast',version:1,created_at:'2026-10-31T08:00:00Z',
  written_by:{user_id:'groom-1',name:'Groom One'},...over});
const err=(status,detail)=>Object.assign(new Error('x'),{response:{status,data:{detail}}});
beforeEach(()=>{jest.clearAllMocks();mockActor={id:'groom-1',role:'groom',barn_id:'barn'};});

test('the panel says the owner never sees these and lists the notes',async()=>{
  api.get.mockResolvedValue({data:{items:[note()]}});
  render(<StaffNotesPanel horseId='h1' userId='groom-1' role='groom'/>);
  expect(await screen.findByTestId('staff-note-n1')).toHaveTextContent('Kicks when girthed fast');
  expect(screen.getByTestId('staff-notes')).toHaveTextContent('the owner never sees these');
  expect(api.get).toHaveBeenCalledWith('/horses/h1/staff-notes',expect.anything());
});

test('left out when the server does not offer staff notes',async()=>{
  for(const status of [403,404]){
    api.get.mockRejectedValueOnce(err(status));
    const {container,unmount}=render(<StaffNotesPanel horseId='h1' userId='groom-1' role='groom'/>);
    await waitFor(()=>expect(api.get).toHaveBeenCalled());
    await waitFor(()=>expect(container).toBeEmptyDOMElement());
    unmount();jest.clearAllMocks();
  }
});

test('a saved note keeps one request id across a resend and a new one after saving',async()=>{
  api.get.mockResolvedValue({data:{items:[]}});
  api.post.mockRejectedValueOnce(err(500)).mockResolvedValue({data:{note:note(),replayed:false}});
  render(<StaffNotesPanel horseId='h1' userId='groom-1' role='groom'/>);
  fireEvent.change(await screen.findByTestId('staff-note-text'),{target:{value:'Kicks when girthed fast'}});
  fireEvent.click(screen.getByTestId('staff-note-save'));
  await waitFor(()=>expect(screen.getByTestId('staff-note-message')).toHaveTextContent('not saved'));
  expect(screen.getByTestId('staff-note-text')).toHaveValue('Kicks when girthed fast');  // nothing typed is lost
  fireEvent.click(screen.getByTestId('staff-note-save'));
  await waitFor(()=>expect(screen.getByTestId('staff-note-text')).toHaveValue(''));
  const [first,second]=api.post.mock.calls.map(c=>c[1].request_id);
  expect(first).toBe(second);
  api.post.mockResolvedValue({data:{note:note({id:'n2'}),replayed:false}});
  fireEvent.change(screen.getByTestId('staff-note-text'),{target:{value:'Another'}});
  fireEvent.click(screen.getByTestId('staff-note-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(3));
  expect(api.post.mock.calls[2][1].request_id).not.toBe(first);
});

test('only the author or management sees edit and archive',async()=>{
  api.get.mockResolvedValue({data:{items:[note({written_by:{user_id:'someone-else',name:'Other'}})]}});
  const {unmount}=render(<StaffNotesPanel horseId='h1' userId='groom-1' role='groom'/>);
  await screen.findByTestId('staff-note-n1');
  expect(screen.queryByText('Edit')).toBeNull();
  unmount();
  render(<StaffNotesPanel horseId='h1' userId='manager-1' role='barn_manager'/>);
  await screen.findByTestId('staff-note-n1');
  expect(screen.getByText('Edit')).toBeInTheDocument();
  expect(screen.getByText('Archive')).toBeInTheDocument();
});

test('a stale edit shows the current text before it can be saved over, then saves to that version',async()=>{
  const changed=note({version:2,text:'Changed by the manager',updated_at:'2026-10-31T09:00:00Z',written_by:{user_id:'groom-1',name:'Groom One'}});
  api.get.mockResolvedValueOnce({data:{items:[note()]}}).mockResolvedValue({data:{items:[changed]}});
  api.patch.mockRejectedValueOnce(err(409,{code:'staff_note_changed',note:changed})).mockResolvedValue({data:{note:{...changed,version:3}}});
  render(<StaffNotesPanel horseId='h1' userId='groom-1' role='groom'/>);
  await screen.findByTestId('staff-note-n1');
  fireEvent.click(screen.getByText('Edit'));
  fireEvent.change(screen.getByTestId('staff-note-edit-text'),{target:{value:'My edit'}});
  fireEvent.click(screen.getByText('Save changes'));
  expect(await screen.findByTestId('staff-note-current')).toHaveTextContent('Changed by the manager');
  expect(screen.getByTestId('staff-note-message')).toHaveTextContent('Someone changed this note');
  expect(screen.getByTestId('staff-note-edit-text')).toHaveValue('My edit');
  expect(api.patch).toHaveBeenNthCalledWith(1,'/horses/h1/staff-notes/n1',{version:1,text:'My edit'},expect.anything());
  fireEvent.click(screen.getByText('Save changes'));
  await waitFor(()=>expect(api.patch).toHaveBeenCalledTimes(2));
  expect(api.patch).toHaveBeenNthCalledWith(2,'/horses/h1/staff-notes/n1',{version:2,text:'My edit'},expect.anything());
});

test('the edit keeps the version it was opened on even when the list refreshes underneath',async()=>{
  api.get.mockResolvedValue({data:{items:[note()]}});
  api.patch.mockResolvedValue({data:{note:note({version:2})}});
  render(<StaffNotesPanel horseId='h1' userId='groom-1' role='groom'/>);
  await screen.findByTestId('staff-note-n1');
  fireEvent.click(screen.getByRole('button',{name:/Edit the staff note/}));
  fireEvent.change(screen.getByTestId('staff-note-edit-text'),{target:{value:'Edited'}});
  fireEvent.click(screen.getByText('Save changes'));
  await waitFor(()=>expect(api.patch).toHaveBeenCalledWith('/horses/h1/staff-notes/n1',{version:1,text:'Edited'},expect.anything()));
});

test('an id already used for other text renews the id, keeps the text and reloads the list',async()=>{
  api.get.mockResolvedValue({data:{items:[]}});
  api.post.mockRejectedValueOnce(err(409,{code:'staff_note_id_reused'})).mockResolvedValue({data:{note:note(),replayed:false}});
  render(<StaffNotesPanel horseId='h1' userId='groom-1' role='groom'/>);
  fireEvent.change(await screen.findByTestId('staff-note-text'),{target:{value:'Tweaked text'}});
  fireEvent.click(screen.getByTestId('staff-note-save'));
  await waitFor(()=>expect(screen.getByTestId('staff-note-message')).toHaveTextContent('already saved'));
  expect(screen.getByTestId('staff-note-text')).toHaveValue('Tweaked text');
  await waitFor(()=>expect(api.get).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByTestId('staff-note-save'));
  await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test('a care-note hint lands here: the panel is the staff-notes anchor and scrolls into view',async()=>{
  const scroll=jest.fn();Element.prototype.scrollIntoView=scroll;
  window.history.replaceState(null,'','/horses/h1?tab=care#staff-notes');
  api.get.mockResolvedValue({data:{items:[]}});
  const {rerender}=render(<StaffNotesPanel horseId='h1' userId='groom-1' role='groom'/>);
  await waitFor(()=>expect(scroll).toHaveBeenCalledTimes(1));
  expect(document.getElementById('staff-notes')).toBe(screen.getByTestId('staff-notes'));
  rerender(<StaffNotesPanel horseId={null} userId='groom-1' role='groom'/>);  // the panel leaves and comes back
  expect(screen.queryByTestId('staff-notes')).toBeNull();
  rerender(<StaffNotesPanel horseId='h1' userId='groom-1' role='groom'/>);
  await screen.findByTestId('staff-notes');
  await new Promise(r=>setTimeout(r,0));
  expect(scroll).toHaveBeenCalledTimes(1);  // once per arrival, not on every reload
  window.history.replaceState(null,'','/');
  delete Element.prototype.scrollIntoView;
});
