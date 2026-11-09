import React,{useState} from 'react';
import {act,render,screen,fireEvent,waitFor} from '@testing-library/react';
import useWorkspaceEditor from './useWorkspaceEditor';
import useProtectedDraft from './useProtectedDraft';
import CareEditorStatus from '../components/CareEditorStatus';
import {api} from '../lib/api';
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'actor',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({activeBarn:{get:()=>null},api:{get:jest.fn(),post:jest.fn()}}));
jest.mock('./useProtectedDraft',()=>({__esModule:true,default:jest.fn()}));
let opts; const accepted=jest.fn();  // the page reloads its rows once reviewed values are accepted
function Harness(){const [form,setForm]=useState({name:'private change'});const e=useWorkspaceEditor({adapter:'admin_facility_editor',subjectId:'facility',form,setForm,onReviewAccepted:()=>accepted()});return <><p>{form.name}</p><CareEditorStatus editor={e}/><button onClick={()=>e.execute('edit',form)}>Save</button></>;}
test('a stale source requires viewing and accepting the exact current values without changing private input',async()=>{
  useProtectedDraft.mockImplementation(o=>{opts=o;return {ready:true,status:'ready',preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true)};});
  api.get.mockResolvedValue({data:{source_version:'original'}});
  api.post.mockRejectedValue({response:{data:{detail:{code:'editor_command_rejected',message:'Record changed'}}}});
  render(<Harness/>);await waitFor(()=>expect(api.get).toHaveBeenCalled());
  act(()=>opts.onRestore({form:{name:'my retained input'},baseVersion:'old'}));
  fireEvent.click(screen.getByText('Save'));await screen.findByText('Record changed');
  api.get.mockResolvedValue({data:{source_version:'reviewed',review:[{label:'current record',values:{name:'other persons saved change'}}]}});
  fireEvent.click(screen.getByRole('button',{name:'Review current saved information'}));
  await screen.findByText('other persons saved change');expect(screen.getByText('my retained input')).toBeInTheDocument();
  expect(api.post.mock.calls[0][1].base_version).toBe('old');expect(api.post).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button',{name:'Use these reviewed values as the starting version'}));
  expect(accepted).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText('Save'));await waitFor(()=>expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].base_version).toBe('reviewed');expect(api.post.mock.calls[1][1].data).toEqual({name:'my retained input'});
});

function SourceHarness(){const [form,setForm]=useState({});const e=useWorkspaceEditor({adapter:'admin_facility_editor',subjectId:'facility',form,setForm});opts.editor=e;return <p data-testid="base">{e.disabled?'off':'on'}</p>;}
test('only the newest version read sets the base: an older answer arriving last is dropped',async()=>{
  useProtectedDraft.mockImplementation(o=>{opts=o;return {ready:true,status:'ready',preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true)};});
  api.get.mockResolvedValue({data:{source_version:'mount'}});
  api.post.mockResolvedValue({data:{state:'completed',request_id:'x',adapter:'admin_facility_editor',action:'save',result:{id:'1'}}});
  render(<SourceHarness/>);await waitFor(()=>expect(api.get).toHaveBeenCalled());
  const late=[];api.get.mockImplementation(()=>new Promise(resolve=>late.push(resolve)));
  let older,newer;
  await act(async()=>{older=opts.editor.refreshSource();});
  await act(async()=>{newer=opts.editor.refreshSource();});
  await act(async()=>{late[1]({data:{source_version:'newer'}});await newer;});
  await act(async()=>{late[0]({data:{source_version:'older'}});await older;});
  await act(async()=>{await opts.editor.execute('save',{});});
  expect(api.post.mock.calls.at(-1)[1].base_version).toBe('newer');
});


function RowsHarness(){const [form,setForm]=useState({});const e=useWorkspaceEditor({adapter:'admin_facility_editor',subjectId:'facility',form,setForm,onSuccess:async()=>{await api.get('/rows');}});opts.editor=e;return null;}
test('a completed action reads the version before the page reloads its rows, so the base is never newer than the rows shown',async()=>{
  useProtectedDraft.mockImplementation(o=>{opts={...o,editor:opts?.editor};return {ready:true,status:'ready',preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true)};});
  let n=0;const reads=[];
  api.get.mockImplementation(async url=>{if(url==='/rows'){reads.push('rows');return {data:[]};}const v=`v${++n}`;reads.push(v);return {data:{source_version:v}};});
  api.post.mockImplementation(async(url,b)=>({data:{state:'completed',request_id:b.request_id,adapter:'admin_facility_editor',action:url.split('/').pop(),result:{id:'1'}}}));
  render(<RowsHarness/>);await waitFor(()=>expect(opts.editor.disabled).toBe(false));
  reads.length=0;
  await act(async()=>{await opts.editor.execute('save',{});});
  expect(reads).toEqual([`v${n}`,'rows']);  // nothing read after the rows: the next action is checked against them
  await act(async()=>{await opts.editor.execute('save',{});});
  expect(api.post.mock.calls[1][1].base_version).toBe(reads[0]);
});

function FailingHarness(){const [form,setForm]=useState({});const e=useWorkspaceEditor({adapter:'admin_facility_editor',subjectId:'facility',form,setForm,onSuccess:async()=>{throw new Error('reload failed');}});opts.editor=e;return null;}
test('if the page fails after a completed action, its rows may be stale, so nothing more is sent until the version is read again',async()=>{
  useProtectedDraft.mockImplementation(o=>{opts={...o,editor:opts?.editor};return {ready:true,status:'ready',preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true)};});
  let n=0;api.get.mockImplementation(async()=>({data:{source_version:`v${++n}`}}));
  api.post.mockReset();api.post.mockImplementation(async(url,b)=>({data:{state:'completed',request_id:b.request_id,adapter:'admin_facility_editor',action:url.split('/').pop(),result:{id:'1'}}}));
  render(<FailingHarness/>);await waitFor(()=>expect(opts.editor.disabled).toBe(false));
  await act(async()=>{await opts.editor.execute('save',{});});
  expect(opts.editor.disabled).toBe(true);
  expect(opts.editor.error).toMatch(/This action was recorded/);  // the failure still reaches the person
  await act(async()=>{await opts.editor.execute('save',{});});
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async()=>{await opts.editor.refreshSource();});  // the page reads again: the editor is back
  expect(opts.editor.disabled).toBe(false);
});
