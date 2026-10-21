import React from 'react';
import {act,fireEvent,render,screen} from '@testing-library/react';
let mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({...jest.requireActual('../lib/api'),api:{get:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import CuratedTimeline from './CuratedTimeline';
const event=(horse='horse',title='Recorded morning feed')=>({id:'event-'+horse,subject_horse_ids:[horse],event_type:'task.completed',category:'feed',occurred_at:'2026-10-19T12:24:47Z',payload_snapshot:{title,outcome:'done'}});
beforeEach(()=>{jest.clearAllMocks();mockActor={id:'owner',role:'horse_owner',barn_id:'barn'};api.get.mockResolvedValue({data:{items:[event()]}});});
test('unavailable history is an explicit error, not a verified empty quiet stretch, and can be refreshed',async()=>{
 api.get.mockRejectedValueOnce({response:{status:404}});render(<CuratedTimeline horseId='horse'/>);
 expect(await screen.findByRole('alert')).toHaveTextContent(/unavailable/i);expect(screen.queryByText('A quiet stretch.')).not.toBeInTheDocument();
 fireEvent.click(screen.getByRole('button',{name:'Refresh recent care'}));expect(await screen.findByText('Recorded morning feed completed')).toBeInTheDocument();
});
test('switching horse hides old events immediately and rejects an old late result',async()=>{
 const view=render(<CuratedTimeline horseId='horse'/>);await screen.findByText('Recorded morning feed completed');
 let old;api.get.mockImplementationOnce(()=>new Promise(resolve=>{old=resolve;}));
 view.rerender(<CuratedTimeline horseId='other'/>);expect(screen.queryByText('Recorded morning feed completed')).not.toBeInTheDocument();
 api.get.mockResolvedValueOnce({data:{items:[event('third','Third horse care')]}});view.rerender(<CuratedTimeline horseId='third'/>);
 await screen.findByText('Third horse care completed');await act(async()=>old({data:{items:[event('other','Old late care')]}}));
 expect(screen.queryByText('Old late care completed')).not.toBeInTheDocument();
});
test.each(['actor','facility'])('forced %s change clears current history and ignores its pending result',async kind=>{
 let old;api.get.mockImplementationOnce(()=>new Promise(resolve=>{old=resolve;}));const view=render(<CuratedTimeline horseId='horse'/>);
 mockActor={...mockActor,...(kind==='actor'?{id:'other-owner'}:{barn_id:'other-barn'})};api.get.mockResolvedValueOnce({data:{items:[]}});
 view.rerender(<CuratedTimeline horseId='horse'/>);await screen.findByText('No recent care activity returned.');
 await act(async()=>old({data:{items:[event()]}}));expect(screen.queryByText('Recorded morning feed completed')).not.toBeInTheDocument();
});
test.each([null,{items:{}},{items:[{id:'invalid',occurred_at:null}]}])('malformed returned history is not an empty or invented dated record',async data=>{
 api.get.mockResolvedValue({data});render(<CuratedTimeline horseId='horse'/>);await screen.findByRole('alert');
 expect(screen.queryByText('No recent care activity returned.')).not.toBeInTheDocument();
});
test('verified empty and existing staff-view query remain distinct from an unavailable request',async()=>{
 api.get.mockResolvedValue({data:{items:[]}});render(<CuratedTimeline horseId='horse' ownerView={false} limit={60}/>);
 await screen.findByText('No recent care activity returned.');expect(screen.queryByRole('alert')).not.toBeInTheDocument();
 expect(api.get).toHaveBeenCalledWith('/horses/horse/timeline?owner_view=false&limit=60',expect.objectContaining({_expectedUser:'owner',_expectedBarn:'barn'}));
});
