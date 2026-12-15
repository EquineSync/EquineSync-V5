import {webcrypto} from 'crypto';
import {TextEncoder,TextDecoder} from 'util';
import {PrivateAttachmentSession} from './privateAttachments';
const binding={user_id:'author',barn_id:'barn',adapter:'message_composer',subject_id:null,record_id:null,source_version:null,draft_id:'draft',schema_version:1};
beforeAll(()=>{Object.defineProperty(globalThis,'crypto',{value:webcrypto,configurable:true});globalThis.TextEncoder=TextEncoder;globalThis.TextDecoder=TextDecoder;});
function fixture(){
 const rows=new Map(),remote=new Map();let offline=false;
 const journal={list:jest.fn(async id=>[...rows.values()].filter(row=>row.draft_id===id)),put:jest.fn(async row=>rows.set(row.id,JSON.parse(JSON.stringify(row)))),remove:jest.fn(async id=>rows.delete(id))};
 const api={post:jest.fn(async(path)=>{if(path==='/recovery-drafts/open')return {data:{draft_id:'draft',binding,key_b64:Buffer.alloc(32,7).toString('base64')}};if(offline)throw Error('offline');if(path.endsWith('/complete'))return {data:{state:'ready'}};return {data:{}};}),put:jest.fn(async(path,data)=>{if(offline)throw Error('offline');if(!path.includes('/chunks/'))remote.set(path.split('/').pop(),{attachment_id:path.split('/').pop(),manifest:data,state:'ready',chunk_count:1});return {data:{}};}),get:jest.fn(async()=>{if(offline)throw Error('offline');return {data:{items:[...remote.values()]}};}),delete:jest.fn(async path=>({data:{attachment_id:path.split('/').pop(),discarded:true}}))};
 const create=()=>new PrivateAttachmentSession({api,descriptor:{adapter:'message_composer'},userId:'author',barnId:'barn',journal});
 const file={name:'PRIVATE NAME.pdf',type:'application/pdf',size:14,arrayBuffer:async()=>new TextEncoder().encode('PRIVATE BYTES!').buffer};
 return {rows,remote,journal,api,create,file,offline:value=>{offline=value;}};
}
const readFile=file=>new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsText(file);});
test('encrypts original bytes and metadata before IndexedDB; reload reauthorizes and restores exact bytes',async()=>{
 const f=fixture(),session=f.create();await session.open();const saved=await session.preserve(f.file);
 expect(JSON.stringify([...f.rows.values()])).not.toMatch(/PRIVATE NAME|PRIVATE BYTES|key_b64/);
 session.lock();const reopened=f.create();const files=await reopened.open();expect(files[0].name).toBe(f.file.name);
 const restored=await reopened.restore(saved.attachment_id);expect(await readFile(restored)).toBe('PRIVATE BYTES!');
 expect(f.api.post.mock.calls.filter(([url])=>url==='/recovery-drafts/open')).toHaveLength(2);
});
test('offline mirror retains ciphertext then retries same immutable chunk identities',async()=>{
 const f=fixture(),session=f.create();await session.open();f.offline(true);const saved=await session.preserve(f.file);expect(saved.state).toBe('device_only');expect(f.rows.size).toBe(1);
 f.offline(false);await session.sync();expect([...f.rows.values()][0].acknowledged).toBe(true);
 const ids=f.api.put.mock.calls.filter(([url])=>!url.includes('/chunks/')).map(([url])=>url);expect(new Set(ids).size).toBe(1);
});
test('current-account mismatch never releases cached file metadata or bytes',async()=>{
 const f=fixture(),session=f.create();await session.open();await session.preserve(f.file);session.lock();
 f.api.post.mockResolvedValue({data:{draft_id:'draft',binding:{...binding,user_id:'someone-else'},key_b64:Buffer.alloc(32,7).toString('base64')}});
 await expect(f.create().open()).rejects.toThrow('context was not confirmed');
});
test('locking prevents restored bytes being returned',async()=>{
 const f=fixture(),session=f.create();await session.open();const saved=await session.preserve(f.file);
 session.lock();await expect(session.restore(saved.attachment_id)).rejects.toThrow('locked');
});
test('only authenticated exact-file discard receipt removes local bytes; accepted source remains retained',async()=>{
 const f=fixture(),session=f.create();await session.open();const saved=await session.preserve(f.file);const row=[...f.rows.values()][0];
 f.remote.get(saved.attachment_id).consumed=true;expect(await session.list()).toEqual([]);expect(f.rows.size).toBe(1);
 f.remote.get(saved.attachment_id).state='discarded';await session.list();expect(f.rows.size).toBe(0);expect(f.journal.remove).toHaveBeenCalledWith(row.id);
});
test('oversize file remains unmodified and never creates a misleading saved entry',async()=>{
 const f=fixture(),session=f.create();await session.open();await expect(session.preserve({...f.file,size:21*1024*1024})).rejects.toThrow('20 MiB');expect(f.rows.size).toBe(0);
});
test('explicit current-authority refusal locks key and never falls back to local file previews',async()=>{
 const f=fixture(),session=f.create();await session.open();await session.preserve(f.file);
 f.api.get.mockRejectedValue({response:{status:403}});await expect(session.list()).rejects.toThrow('access has changed');expect(session.key).toBeNull();expect(f.rows.size).toBe(1);
});
test('follows attachment inventory pages before considering cached consumed files active',async()=>{
 const f=fixture(),session=f.create();await session.open();const saved=await session.preserve(f.file);const entry=f.remote.get(saved.attachment_id);
 f.api.get.mockImplementation(async url=>url.includes('?after=')?{data:{items:[{...entry,consumed:true}]}}:{data:{items:[],next_after:'cursor'}});
 expect(await session.list()).toEqual([]);expect(f.rows.size).toBe(1);
});
test('a list read without the server says so, even when this device holds no copies (FF-28-R010)',async()=>{
 // An empty offline list must not read as an empty account list: a file kept on another device may still be there.
 const f=fixture(),session=f.create();await session.open();expect(session.listedOffline).toBe(false);
 f.offline(true);expect(await session.list()).toEqual([]);expect(session.listedOffline).toBe(true);
 f.offline(false);await session.list();expect(session.listedOffline).toBe(false);
});
