// FF-21-R003: the reassign form and Today's store of forms (useReassignForms). Answers that arrive after the page's
// sign-in or barn changed are ignored (useOperationalContext's capture()), a locked page offers and sends nothing,
// and one attempt keeps one client_reassign_id until it is answered, refused or closed.
import React from 'react';
import {act,fireEvent,render,screen} from '@testing-library/react';
jest.mock('../../lib/api',()=>({api:{get:jest.fn(),post:jest.fn()}}));
import {api} from '../../lib/api';
import ReassignTask,{useReassignForms} from './ReassignTask';

const task={id:'hay',title:'Morning hay',status:'due',assignee_user_id:null};
let live; let forms;
const capture=()=>()=>live;
const config={_expectedUser:'lead',_expectedBarn:'barn'};
function Harness({shown=task,locked=false,onChanged}){
  forms=useReassignForms({capture,requestConfig:config,locked,onChanged});
  return <ReassignTask task={shown} reassign={forms}/>;
}
beforeEach(()=>{jest.clearAllMocks();live=true;api.get.mockResolvedValue({data:{items:[]}});});
const mount=(props={})=>{
  const onChanged=props.onChanged||jest.fn();
  const view=render(<Harness {...props} onChanged={onChanged}/>);
  return {onChanged,view};
};
const openForm=async()=>{await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-open'));});};
const fill=(target,reason)=>{
  fireEvent.change(screen.getByTestId('reassign-hay-target'),{target:{value:target}});
  fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:reason}});
};
const send=async()=>{await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-send'));});};
const keep=async()=>{await act(async()=>{fireEvent.click(screen.getByTestId('reassign-hay-keep'));});};
const ids=()=>api.post.mock.calls.map(call=>call[1].client_reassign_id);

describe('answers after the sign-in or barn changed',()=>{
  test('a move answered after the context changed shows nothing and reads nothing again',async()=>{
    let answer;
    api.post.mockImplementation(()=>new Promise(resolve=>{answer=resolve;}));
    const {onChanged}=mount();
    await openForm();fill('role:groom','Covering');await send();
    live=false;
    await act(async()=>{answer({data:{task:{},reassignment:{id:'trs_1'},replayed:false}});});
    expect(screen.queryByTestId('reassign-hay-done')).not.toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });
  test('a refusal answered after the context changed is not shown',async()=>{
    let fail;
    api.post.mockImplementation(()=>new Promise((_resolve,reject)=>{fail=reject;}));
    const {onChanged}=mount();
    await openForm();fill('role:groom','Covering');await send();
    live=false;
    await act(async()=>{fail({response:{status:409,data:{detail:{code:'care_reassign_stale',message:'This task was moved since you opened it; reload it.',current:{assignee_user_id:'groom-1',assignee_role:null}}}}});});
    expect(screen.queryByText('This task was moved since you opened it; reload it.')).not.toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });
  test('a staff list answered after the context changed is not listed',async()=>{
    let answer;
    api.get.mockImplementation(()=>new Promise(resolve=>{answer=resolve;}));
    mount();
    await openForm();
    live=false;
    await act(async()=>{answer({data:{items:[{id:'groom-2',full_name:'Gina Groom',role:'groom'}]}});});
    expect(screen.queryByText('Gina Groom (groom)')).not.toBeInTheDocument();
  });
});

describe('a locked page',()=>{
  test('offers a disabled Reassign, and opening it in code opens nothing and reads no staff',async()=>{
    mount({locked:true});
    expect(screen.getByTestId('reassign-hay-open')).toBeDisabled();
    await act(async()=>{forms.open(task);});
    expect(screen.queryByTestId('reassign-hay-target')).not.toBeInTheDocument();
    expect(api.get).not.toHaveBeenCalled();
  });
  test('a form open when the page locks sends nothing, even when asked in code',async()=>{
    const {view,onChanged}=mount();
    await openForm();fill('role:groom','Covering');
    view.rerender(<Harness locked onChanged={onChanged}/>);
    expect(screen.getByTestId('reassign-hay-send')).toBeDisabled();
    await act(async()=>{await forms.send(task);});
    expect(api.post).not.toHaveBeenCalled();
  });
});

describe('the attempt id',()=>{
  test('closing the form after an unanswered attempt reads the board again, and only that close makes the same move a new attempt',async()=>{
    api.post.mockRejectedValue(new Error('Network Error'));
    const {onChanged}=mount();
    await openForm();fill('role:groom','Covering');await send();
    await keep();
    expect(onChanged).toHaveBeenCalledTimes(1);
    // The same choice and the same words again: nothing but keep() has set the first id aside.
    await openForm();fill('role:groom','Covering');await send();
    expect(ids()).toHaveLength(2);
    expect(ids()[1]).not.toBe(ids()[0]);
  });
  test('without a close, the same move resent keeps its id',async()=>{
    api.post.mockRejectedValue(new Error('Network Error'));
    mount();
    await openForm();fill('role:groom','Covering');await send();await send();
    expect(ids()[1]).toBe(ids()[0]);
  });
  test('closing the form with no attempt out does not read the board again',async()=>{
    const {onChanged}=mount();
    await openForm();fill('role:groom','Covering');
    await keep();
    expect(onChanged).not.toHaveBeenCalled();
    expect(screen.getByTestId('reassign-hay-open')).toBeInTheDocument();
  });
  test('a 401 asks for a new sign-in, and the next try is a new attempt',async()=>{
    api.post.mockImplementationOnce(()=>Promise.reject({response:{status:401,data:{detail:'Not authenticated'}}}))
      .mockImplementationOnce(()=>Promise.reject(new Error('Network Error')));
    const {onChanged}=mount();
    await openForm();fill('role:groom','Covering');await send();
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('Sign in again, then try this move again.');
    expect(screen.queryByText('Not authenticated')).not.toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
    await send();
    expect(api.post).toHaveBeenCalledTimes(2);
    expect(ids()[1]).not.toBe(ids()[0]);
  });
});

describe('a task that closes',()=>{
  test('keeps the result already said, and offers no move',async()=>{
    api.post.mockResolvedValue({data:{task:{},reassignment:{id:'trs_1'},replayed:false}});
    const {view,onChanged}=mount();
    await openForm();fill('role:groom','Covering');await send();
    view.rerender(<Harness shown={{...task,status:'completed'}} onChanged={onChanged}/>);
    expect(screen.getByTestId('reassign-hay-done')).toHaveTextContent('Moved to anyone with the groom role. Your reason is recorded with the move.');
    expect(screen.queryByTestId('reassign-hay-open')).not.toBeInTheDocument();
  });
  test('keeps the refusal already said, and offers no move',async()=>{
    api.post.mockImplementation(()=>Promise.reject({response:{status:409,data:{detail:{code:'care_task_closed',message:'This task is completed; it can no longer be moved.'}}}}));
    const {view,onChanged}=mount();
    await openForm();fill('role:groom','Covering');await send();
    view.rerender(<Harness shown={{...task,status:'completed'}} onChanged={onChanged}/>);
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('This task is completed; it can no longer be moved.');
    expect(screen.queryByTestId('reassign-hay-open')).not.toBeInTheDocument();
    expect(screen.queryByTestId('reassign-hay-target')).not.toBeInTheDocument();
  });
  test('with nothing said, shows nothing',()=>{
    mount({shown:{...task,status:'completed'}});
    expect(screen.queryByTestId('reassign-hay')).not.toBeInTheDocument();
  });
});

const STAFF={data:{items:[{id:'groom-1',full_name:'Gina Groom',role:'groom'},{id:'groom-2',full_name:'Hal Hand',role:'groom'}]}};
const STALE={response:{status:409,data:{detail:{code:'care_reassign_stale',message:'This task was moved since you opened it; reload it.',
  current:{assignee_user_id:'groom-2',assignee_role:null}}}}};

describe('the holder line and the 409 words',()=>{
  test('the holder named is the one the move is sent from: from when the form opened until a 409, then the board\'s',async()=>{
    api.get.mockResolvedValue(STAFF);
    api.post.mockRejectedValue(STALE);
    const {view,onChanged}=mount({shown:{...task,assignee_user_id:'groom-1'}});
    await openForm();
    expect(screen.getByTestId('reassign-hay-holder')).toHaveTextContent(/^This moves it from Gina Groom\.$/);
    view.rerender(<Harness shown={{...task,assignee_user_id:'groom-2'}} onChanged={onChanged}/>);   // another lead moved it
    expect(screen.getByTestId('reassign-hay-holder')).toHaveTextContent(/^This moves it from Gina Groom\.$/);
    fill('role:groom','Covering');await send();
    expect(api.post.mock.calls[0][1].expected_assignee_user_id).toBe('groom-1');
    expect(screen.getByTestId('reassign-hay-holder')).toHaveTextContent(/^This moves it from Hal Hand\.$/);
  });
  test('right after a 409, until the board is read again, nobody is named: the board still shows the refused holder',async()=>{
    api.get.mockResolvedValue(STAFF);
    api.post.mockRejectedValue(STALE);
    const {view,onChanged}=mount({shown:{...task,assignee_user_id:'groom-1'}});
    await openForm();fill('role:groom','Covering');await send();
    expect(onChanged).toHaveBeenCalledTimes(1);   // the board is read again
    expect(screen.queryByTestId('reassign-hay-holder')).not.toBeInTheDocument();
    view.rerender(<Harness shown={{...task,assignee_user_id:'groom-2'}} onChanged={onChanged}/>);   // that read lands
    expect(screen.getByTestId('reassign-hay-holder')).toHaveTextContent(/^This moves it from Hal Hand\.$/);
  });
  test('the server\'s 409 words stay through edits until Try again; a form\'s own words go on the next edit',async()=>{
    api.post.mockRejectedValue(STALE);
    mount({shown:{...task,assignee_user_id:'groom-1'}});
    await openForm();
    fireEvent.change(screen.getByTestId('reassign-hay-target'),{target:{value:'role:groom'}});
    await send();   // no reason yet: the form's own words
    expect(screen.getByTestId('reassign-hay-problem')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:'Covering'}});
    expect(screen.queryByTestId('reassign-hay-problem')).not.toBeInTheDocument();
    await send();   // the server refuses: the task moved
    fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:'Covering the evening'}});
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent('This task was moved since you opened it; reload it.');
    expect(screen.getByTestId('reassign-hay-send')).toHaveTextContent('Try again');
    // After a 409 the form's own words still go on the next edit; only the server's are kept.
    fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:''}});
    await send();
    expect(screen.getByTestId('reassign-hay-problem')).toHaveTextContent(/^Say why this task is moving\.$/);
    fireEvent.change(screen.getByTestId('reassign-hay-reason'),{target:{value:'Covering'}});
    expect(screen.queryByTestId('reassign-hay-problem')).not.toBeInTheDocument();
  });
});

describe('the staff list',()=>{
  const listed=()=>screen.queryByRole('option',{name:'Gina Groom (groom)'});
  test('a list already read stays while it is read again, and when that read fails',async()=>{
    let fail;
    api.get.mockResolvedValueOnce(STAFF).mockImplementationOnce(()=>new Promise((_resolve,reject)=>{fail=reject;}));
    mount();
    await openForm();
    expect(listed()).toBeInTheDocument();
    await keep();
    await openForm();   // reads the list again
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(listed()).toBeInTheDocument();
    await act(async()=>{fail({response:{status:500,data:{}}});});
    expect(listed()).toBeInTheDocument();
  });
});

test('the Reassign button names its task',()=>{
  mount();
  expect(screen.getByRole('button',{name:'Reassign Morning hay'})).toBe(screen.getByTestId('reassign-hay-open'));
});

test('the form says which field the move clears',async()=>{
  mount();
  await openForm();
  expect(screen.queryByTestId('reassign-hay-clears')).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId('reassign-hay-target'),{target:{value:'role:groom'}});
  expect(screen.getByTestId('reassign-hay-clears')).toHaveTextContent('The task moves to anyone with this role; its assigned person is cleared.');
});
