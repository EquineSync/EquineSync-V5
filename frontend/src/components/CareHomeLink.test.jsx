// FF-09-R009: Today shows the Care link only where the care views are on for this person.
import React from 'react';
import {render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
let mockActor={id:'groom-1',role:'groom',barn_id:'barn'};
jest.mock('../context/AuthContext',()=>({useAuth:()=>({user:mockActor})}));
jest.mock('../lib/api',()=>({api:{get:jest.fn()},activeBarn:{get:()=>mockActor.barn_id}}));
import {api} from '../lib/api';
import CareHomeLink,{forgetCareViewsAvailability} from './CareHomeLink';
import {featureHomeForPath} from '../lib/featureHomes';
beforeEach(()=>{jest.clearAllMocks();forgetCareViewsAvailability();});

test('shown where the views answer, hidden where they are off or refused',async()=>{
  api.get.mockResolvedValueOnce({data:{view:null}});
  const {unmount}=render(<MemoryRouter><CareHomeLink/></MemoryRouter>);
  expect(await screen.findByTestId('today-care-link')).toHaveAttribute('href','/care');
  expect(api.get).toHaveBeenCalledWith('/care/views/preference');
  unmount();forgetCareViewsAvailability();
  for(const status of [404,403]){
    api.get.mockRejectedValueOnce(Object.assign(new Error('x'),{response:{status}}));
    const r=render(<MemoryRouter><CareHomeLink/></MemoryRouter>);
    await waitFor(()=>expect(api.get).toHaveBeenCalled());
    await new Promise(res=>setTimeout(res,0));
    expect(screen.queryByTestId('today-care-link')).toBeNull();
    r.unmount();jest.clearAllMocks();
  }
});

test('/care is a feature home, so Back from a horse returns to the Care list it came from',()=>{
  expect(featureHomeForPath('/care')).toBe('/care');
});
