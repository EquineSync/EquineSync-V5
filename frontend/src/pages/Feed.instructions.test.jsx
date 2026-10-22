import React from 'react';
import {render,screen} from '@testing-library/react';
let mockTask;
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:{id:'worker',role:'groom',barn_id:'barn'}})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=> 'barn'}}));
jest.mock('../lib/engineTasks',()=>({...jest.requireActual('../lib/engineTasks'),useEngineTasksToday:()=>({tasks:[mockTask],horses:{horse:{name:'Juniper'}},loading:false,complete:jest.fn(),skip:jest.fn(),syncStateForTask:()=>null})}));
import {api} from '../lib/api';
import Feed from './Feed';
beforeEach(()=>{jest.clearAllMocks();mockTask={id:'meal',template_id:'template',category:'feed',status:'due',title:'Morning feed',scheduled_at:'2026-10-19T12:00:00Z',linked_horse_ids:['horse'],payload:{meal:'morning',hay_type:'Timothy',hay_lbs:1,grain_type:'Senior',grain_lbs:0,supplements:'Salt',instructions:'Soak the recorded ration.'}};
 api.get.mockResolvedValue({data:{horse_id:'horse',feed_plan:'Current plan',meals:[{feed_template_id:'feed',task_template_id:'template',meal:'morning',time:'07:00',ration:'Current recorded ration',instructions:'Use the blue bucket.',on_schedule:true}]}});
});
test('the actual generated feed schema renders string supplements, ration and instructions without array assumptions',async()=>{
 render(<Feed/>);expect(screen.getByText('Scheduled instructions')).toBeInTheDocument();
 expect(screen.getByText(/Timothy/)).toBeInTheDocument();expect(screen.getByText(/Senior/)).toBeInTheDocument();
 expect(screen.getByText('Salt')).toBeInTheDocument();expect(screen.getByText('Soak the recorded ration.')).toBeInTheDocument();
 expect(await screen.findByText('Use the blue bucket.')).toBeInTheDocument();
 expect(api.get).toHaveBeenCalledWith('/horses/horse/feed',expect.objectContaining({_expectedUser:'worker',_expectedBarn:'barn'}));
});
test('legacy array supplements and amount/unit remain readable alongside current plan',async()=>{
 mockTask.payload={feed_type:'Legacy cubes',amount:2,unit:'scoops',supplements:['Salt','Oil'],instructions:'Legacy instruction.'};
 render(<Feed/>);expect(screen.getByText(/Legacy cubes/)).toBeInTheDocument();expect(screen.getByText(/2 scoops/)).toBeInTheDocument();
 expect(screen.getByText('Legacy instruction.')).toBeInTheDocument();expect(await screen.findByText('Current recorded ration')).toBeInTheDocument();
});
