import React from 'react';
import {render,screen,fireEvent,waitFor} from '@testing-library/react';
jest.mock('sonner',()=>({toast:{success:jest.fn(),error:jest.fn()}}));
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'manager',barn_id:'barn',role:'barn_manager'}})}));
jest.mock('../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../hooks/useProtectedDraft',()=>()=>({ready:true,preserve:jest.fn(async()=>true),complete:jest.fn(async()=>true),guardLeave:action=>action()}));
jest.mock('./onboarding/OperationalRecoveryStatus',()=>()=>null);
import {api} from '../lib/api';
import QuietHoursCard from './QuietHoursCard';
const barnWith=(extra)=>async url=>({data:url.startsWith('/editor-sources/')?{source_version:'clock-v1'}:{id:'barn',name:'Barn',timezone:'America/New_York',quiet_hours_enabled:false,quiet_hours_start:'21:00',quiet_hours_end:'06:30',...extra}});
test('a zone nobody chose shows as not set, and nothing saves until one is picked',async()=>{
 api.get.mockImplementation(barnWith({timezone_stored:false}));
 api.post.mockImplementation(async(url,body)=>({data:{request_id:body.request_id,adapter:'notification_barn_clock',action:'save',state:'completed',result:{ok:true,status:'saved'}}}));
 render(<QuietHoursCard/>);await waitFor(()=>expect(screen.getByTestId('barn-timezone')).toBeEnabled());
 await waitFor(()=>expect(screen.getByTestId('barn-timezone')).toHaveDisplayValue('Not set'));
 expect(screen.getByTestId('barn-timezone-unset')).toBeInTheDocument();
 expect(screen.getByTestId('quiet-hours-save')).toBeDisabled();
 fireEvent.submit(screen.getByTestId('quiet-hours-save').closest('form'));expect(api.post).not.toHaveBeenCalled();
 fireEvent.change(screen.getByTestId('barn-timezone'),{target:{value:'America/Denver'}});
 expect(screen.queryByTestId('barn-timezone-unset')).not.toBeInTheDocument();
 await waitFor(()=>expect(screen.getByTestId('quiet-hours-save')).toBeEnabled());
 fireEvent.click(screen.getByTestId('quiet-hours-save'));
 await waitFor(()=>expect(api.post).toHaveBeenCalled());expect(api.post.mock.calls[0][1].data.timezone).toBe('America/Denver');expect(api.post.mock.calls[0][1].data).not.toHaveProperty('timezone_stored');
});
test.each([[true],[undefined]])('a stored zone is shown as it is (stored: %p)',async(stored)=>{
 api.get.mockImplementation(barnWith({timezone_stored:stored}));
 render(<QuietHoursCard/>);await waitFor(()=>expect(screen.getByTestId('barn-timezone')).toHaveDisplayValue('America/New_York'));
 expect(screen.queryByTestId('barn-timezone-unset')).not.toBeInTheDocument();
});
test('saves only current clock fields through a protected command and fresh source version',async()=>{
 api.get.mockImplementation(async url=>({data:url.startsWith('/editor-sources/')?{source_version:'clock-v1'}:{id:'barn',name:'Barn',timezone:'America/Chicago',quiet_hours_enabled:false,quiet_hours_start:'21:00',quiet_hours_end:'06:30'}}));
 api.post.mockImplementation(async(url,body)=>({data:{request_id:body.request_id,adapter:'notification_barn_clock',action:'save',state:'completed',result:{ok:true,status:'saved'}}}));
 render(<QuietHoursCard/>);await waitFor(()=>expect(screen.getByTestId('barn-timezone')).toBeEnabled());
 fireEvent.change(screen.getByTestId('barn-timezone'),{target:{value:'America/Denver'}});fireEvent.click(screen.getByTestId('quiet-hours-enabled'));fireEvent.change(screen.getByTestId('quiet-hours-end'),{target:{value:'07:00'}});fireEvent.click(screen.getByTestId('quiet-hours-save'));
 await waitFor(()=>expect(api.post).toHaveBeenCalledWith('/editor-commands/notification_barn_clock/save',expect.objectContaining({base_version:'clock-v1',data:{timezone:'America/Denver',quiet_hours_enabled:true,quiet_hours_start:'21:00',quiet_hours_end:'07:00'}}),expect.objectContaining({_expectedUser:'manager',_expectedBarn:'barn'})));
 expect(api.post.mock.calls[0][1].data).not.toHaveProperty('name');
});
