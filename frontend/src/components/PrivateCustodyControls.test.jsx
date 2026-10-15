import React from 'react';
import {render,screen,fireEvent,act,waitFor} from '@testing-library/react';
import {PrivateClosureExportDownload} from './PrivateCustodyControls';
import {api} from '../lib/api';
jest.mock('../lib/api',()=>({api:{post:jest.fn()}}));
const deferred=()=>{let resolve;const promise=new Promise(r=>{resolve=r;});return {promise,resolve};};
beforeEach(()=>{api.post.mockReset();URL.createObjectURL=jest.fn(()=>'blob:private-export');URL.revokeObjectURL=jest.fn();jest.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(()=>{});});
afterEach(()=>jest.restoreAllMocks());
test('a late export for the previous code cannot expose its manifest or download',async()=>{
 const first=deferred();api.post.mockReturnValueOnce(first.promise);render(<PrivateClosureExportDownload/>);
 fireEvent.change(screen.getByLabelText('Private export recovery code'),{target:{value:'first-code'}});fireEvent.click(screen.getByText('Download frozen private inputs'));
 fireEvent.change(screen.getByLabelText('Private export recovery code'),{target:{value:'second-code'}});
 await act(async()=>first.resolve({data:{drafts:[{draft_id:'old',attachments:[{attachment_id:'old-file',metadata:{name:'old-private-file.pdf'}}]}]}}));
 expect(screen.queryByText('Download old-private-file.pdf')).toBeNull();expect(URL.createObjectURL).not.toHaveBeenCalled();
});
test('frozen file inventory supports subsequent pages without replacing original entries',async()=>{
 api.post.mockResolvedValueOnce({data:{drafts:[{draft_id:'draft',attachments:[{attachment_id:'one',metadata:{name:'one.pdf'}}],attachments_next_after:'one'}]}}).mockResolvedValueOnce({data:{items:[{attachment_id:'two',metadata:{name:'two.pdf'}}],next_after:null}});
 render(<PrivateClosureExportDownload/>);fireEvent.change(screen.getByLabelText('Private export recovery code'),{target:{value:'current-code'}});fireEvent.click(screen.getByText('Download frozen private inputs'));
 fireEvent.click(await screen.findByText('Load more retained files'));
 expect(await screen.findByText('Download two.pdf')).toBeInTheDocument();expect(screen.getByText('Download one.pdf')).toBeInTheDocument();
 await waitFor(()=>expect(screen.queryByText('Load more retained files')).toBeNull());
 expect(api.post).toHaveBeenLastCalledWith('/account/private-closure-export/draft/attachments',{recovery_code:'current-code',after:'one'});
});
