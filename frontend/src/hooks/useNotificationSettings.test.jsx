import React from 'react';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import useNotificationSettings from './useNotificationSettings';
import useProtectedDraft from './useProtectedDraft';
import {api} from '../lib/api';

jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'manager',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('./useProtectedDraft',()=>({__esModule:true,default:jest.fn()}));
let options,resolveSettings;
function Harness(){
 const {form,setForm,loaded}=useNotificationSettings({adapter:'notification_barn_clock',url:'/settings',defaults:{timezone:'UTC'},label:'Clock'});
 return <><output>{loaded?'loaded':'loading'}</output><input aria-label="Timezone" value={form.timezone} onChange={event=>setForm({timezone:event.target.value})}/></>;
}
beforeEach(()=>{
 api.get.mockReset();api.post.mockReset();
 api.get.mockImplementation(url=>url==='/settings'?new Promise(resolve=>{resolveSettings=resolve;}):Promise.resolve({data:{source_version:'v1'}}));
 useProtectedDraft.mockImplementation(value=>{options=value;return{ready:true,preserve:jest.fn(),complete:jest.fn()};});
});
test('loading saved settings is clean; an actual edit becomes privately recoverable',async()=>{
 render(<Harness/>);
 await act(async()=>resolveSettings({data:{timezone:'America/Chicago'}}));
 expect(screen.getByLabelText('Timezone')).toHaveValue('America/Chicago');expect(options.dirty).toBe(false);
 fireEvent.change(screen.getByLabelText('Timezone'),{target:{value:'America/Denver'}});
 expect(options.dirty).toBe(true);expect(options.value.form.timezone).toBe('America/Denver');expect(api.post).not.toHaveBeenCalled();
});
test('late settings read cannot overwrite restored private input',async()=>{
 render(<Harness/>);
 act(()=>options.onRestore({form:{timezone:'America/Denver'},baseVersion:'v0'}));
 await act(async()=>resolveSettings({data:{timezone:'America/Chicago'}}));
 expect(screen.getByLabelText('Timezone')).toHaveValue('America/Denver');expect(options.dirty).toBe(true);
});
test('discard reloads official settings without creating another unsaved draft',async()=>{
 render(<Harness/>);await act(async()=>resolveSettings({data:{timezone:'America/Chicago'}}));
 fireEvent.change(screen.getByLabelText('Timezone'),{target:{value:'America/Denver'}});
 act(()=>options.onDiscard());await act(async()=>resolveSettings({data:{timezone:'America/Chicago'}}));
 await waitFor(()=>expect(screen.getByLabelText('Timezone')).toHaveValue('America/Chicago'));expect(options.dirty).toBe(false);
});
