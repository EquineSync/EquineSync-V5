import React from 'react';
import {act,fireEvent,render,screen} from '@testing-library/react';
let mockActor={id:'worker',role:'groom',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn(),post:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import FeedTaskInstructions from './FeedTaskInstructions';
import {scheduledFeedLines} from '../lib/feedTaskPresentation';
const task=(horse='horse')=>({id:'task',template_id:'template',category:'feed',linked_horse_ids:[horse],payload:{hay_type:'Hay',hay_lbs:1,instructions:'Scheduled snapshot'}});
const response=(horse='horse',instruction='Current instruction')=>({data:{horse_id:horse,feed_plan:'Current recorded plan',meals:[{feed_template_id:'meal',task_template_id:'template',meal:'morning',time:'07:00',ration:'Current ration',instructions:instruction,on_schedule:true}]}});
beforeEach(()=>{jest.clearAllMocks();mockActor={id:'worker',role:'groom',barn_id:'barn'};api.get.mockResolvedValue(response());});
test('current failure is not empty and does not copy scheduled snapshot into a current claim',async()=>{
 api.get.mockRejectedValueOnce({response:{status:404}});render(<FeedTaskInstructions task={task()}/>);
 expect(screen.getByText('Scheduled snapshot')).toBeInTheDocument();expect(await screen.findByRole('alert')).toHaveTextContent('unavailable');
 expect(screen.queryByText('No current meals are recorded.')).not.toBeInTheDocument();
 fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));await screen.findByText('Current instruction');
 expect(api.post).not.toHaveBeenCalled();
});
test.each(['actor','facility','horse'])('forced %s change hides old current instructions and rejects late responses',async kind=>{
 const view=render(<FeedTaskInstructions task={task()}/>);await screen.findByText('Current instruction');
 let old;api.get.mockImplementationOnce(()=>new Promise(resolve=>{old=resolve;}));
 fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));
 api.get.mockImplementation(()=>new Promise(()=>{}));
 if(kind==='actor')mockActor={...mockActor,id:'other-worker'};
 if(kind==='facility')mockActor={...mockActor,barn_id:'other-barn'};
 view.rerender(<FeedTaskInstructions task={task(kind==='horse'?'other-horse':'horse')}/>);
 expect(screen.queryByText('Current instruction')).not.toBeInTheDocument();
 await act(async()=>old(response('horse','Old late instruction')));
 expect(screen.queryByText('Old late instruction')).not.toBeInTheDocument();expect(api.post).not.toHaveBeenCalled();
});
test.each([['wrong horse',{horse_id:'other',meals:[]}],['malformed meals',{horse_id:'horse',meals:{}}],['untyped current instruction',{horse_id:'horse',meals:[{feed_template_id:'meal',on_schedule:true,instructions:{private:'not displayable'}}]}]])('%s source is unavailable, not a trusted current plan',async(_label,value)=>{
 api.get.mockResolvedValue({data:value});render(<FeedTaskInstructions task={task()}/>);await screen.findByRole('alert');
 expect(screen.queryByText('No current meals are recorded.')).not.toBeInTheDocument();expect(screen.queryByText('not displayable')).not.toBeInTheDocument();
});
test('refresh hides old current instructions while pending and keeps them hidden after denial',async()=>{
 render(<FeedTaskInstructions task={task()}/>);await screen.findByText('Current instruction');
 let old;api.get.mockImplementationOnce(()=>new Promise(resolve=>{old=resolve;}));fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));
 const oldView=screen.getByTestId('feed-instructions-task');expect(oldView).toHaveTextContent('Loading current feed instructions');
 await act(async()=>old(response('horse','Newly verified current')));await screen.findByText('Newly verified current');
 api.get.mockRejectedValueOnce(new Error('denied'));fireEvent.click(screen.getByRole('button',{name:'Refresh feed instructions'}));await screen.findByRole('alert');
 expect(screen.queryByText('Newly verified current')).not.toBeInTheDocument();
});
test('a zero or blank amount with no feed named lists no feed; missing unit and malformed values retain truthful planned display without invented defaults',()=>{
 // FF-05-R002-A: setup stored a blank amount as 0, so a 0 is not "0 lb" of a feed nobody named.
 expect(scheduledFeedLines({hay_lbs:0,grain_lbs:null,supplements:['Salt',{private:'DO NOT SHOW'}],instructions:'Literal'})).toEqual(['Salt','Some supplement details are unavailable','Literal']);
 expect(scheduledFeedLines({amount:0})).toEqual(['0 (unit not recorded)']);
 expect(scheduledFeedLines({hay_lbs:Infinity,supplements:{private:'DO NOT SHOW'}})).toEqual(['Hay: amount unavailable','Supplement details are unavailable']);
 expect(scheduledFeedLines(null)).toEqual([]);
});
// FF-05-R002-A, words approved 27 Dec (card Q28 A7).
const notSet=label=>`${label} · amount not set. Ask a barn manager for the amount before feeding.`;
test.each([undefined,null,'',0,-2])('a named hay whose amount is %p reads as not set and asks for the amount',hay_lbs=>{
 expect(scheduledFeedLines({hay_type:'Timothy',hay_lbs})).toEqual([notSet('Hay: Timothy')]);
});
test('a named grain with 0 reads as not set; a set amount, an amount with no name and a malformed one read as before',()=>{
 expect(scheduledFeedLines({grain_type:'Sweet feed',grain_lbs:0})).toEqual([notSet('Grain: Sweet feed')]);
 expect(scheduledFeedLines({hay_type:'Timothy',hay_lbs:6,grain_type:'Sweet feed',grain_lbs:3})).toEqual(['Hay: Timothy · 6 lb','Grain: Sweet feed · 3 lb']);
 expect(scheduledFeedLines({hay_lbs:5})).toEqual(['Hay: 5 lb']);
 expect(scheduledFeedLines({hay_type:'Timothy',hay_lbs:'5'})).toEqual(['Hay: Timothy · amount unavailable']);
});
test('the feeder opening a task whose meal has no hay amount sees the ask-a-manager line',async()=>{
 render(<FeedTaskInstructions task={{...task(),payload:{hay_type:'Timothy',hay_lbs:0,instructions:'Scheduled snapshot'}}}/>);
 expect(screen.getByText(notSet('Hay: Timothy'))).toBeInTheDocument();
 expect(screen.queryByText(/0 lb/)).not.toBeInTheDocument();
 await screen.findByText('Current instruction');
});
