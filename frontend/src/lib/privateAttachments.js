import { importDraftKey } from './protectedDraftJournal';

export const PRIVATE_ATTACHMENT_CHUNK = 256 * 1024;
const encode = bytes => btoa(Array.from(bytes, b => String.fromCharCode(b)).join(''));
const decode = value => Uint8Array.from(atob(value), c => c.charCodeAt(0));
const aad = (draft, attachment, part) => new TextEncoder().encode(JSON.stringify({ attachment_id: attachment, draft_id: draft, format: 1, part }));
const hash = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), b => b.toString(16).padStart(2, '0')).join('');
export const attachmentJournal = (indexedDB = globalThis.indexedDB) => {
  const transaction = (mode, action) => new Promise((resolve, reject) => {
    if (!indexedDB) return reject(new Error('Encrypted attachment storage is unavailable. Keep this page open.'));
    const request = indexedDB.open('equinesync_private_attachments_v1', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('files', { keyPath: 'id' });
    request.onerror = request.onblocked = () => reject(new Error('Encrypted attachment storage could not open.'));
    request.onsuccess = () => {
      const db = request.result, tx = db.transaction('files', mode); let result;
      tx.oncomplete = () => { db.close(); resolve(result); };
      tx.onerror = tx.onabort = () => { db.close(); reject(new Error('The file was not preserved on this device.')); };
      try { action(tx.objectStore('files'), value => { result = value; }); } catch { tx.abort(); }
    };
  });
  return {
    list: draft => transaction('readonly', (store, done) => { const r = store.getAll(); r.onsuccess = () => done(r.result.filter(x => x.draft_id === draft)); }),
    put: value => transaction('readwrite', store => store.put(value)),
    // Called only after an authenticated exact-file discard receipt.
    remove: id => transaction('readwrite', store => store.delete(id)),
  };
};

export class PrivateAttachmentSession {
  constructor({ api, descriptor, userId, barnId, journal = attachmentJournal() }) {
    Object.assign(this, { api, descriptor, userId, barnId, journal }); this.locked = false;
    this.config = { _expectedUser: userId, _expectedBarn: barnId };
  }
  assertOpen() { if (this.locked || !this.key || !this.draftId) throw new Error('Private files are locked until current access is confirmed.'); }
  async open() {
    const { data } = await this.api.post('/recovery-drafts/open', this.descriptor, this.config);
    const expected = { user_id: this.userId, barn_id: this.barnId, adapter: this.descriptor.adapter, subject_id: this.descriptor.subject_id || null, record_id: this.descriptor.record_id || null, source_version: this.descriptor.source_version || null };
    if (this.locked || data.binding?.draft_id !== data.draft_id || Object.entries(expected).some(([k,v]) => data.binding?.[k] !== v)) throw new Error('Private file context was not confirmed.');
    this.draftId = data.draft_id;
    const key = await importDraftKey(data.key_b64); delete data.key_b64;
    if (this.locked) return [];
    this.key = key; return this.list();
  }
  lock() { this.locked = true; this.key = null; }
  rejectRevocation(error) { if ([401,403,404].includes(error?.response?.status)) { this.lock(); throw new Error('Private file access has changed. Reopen after current access is confirmed.'); } }
  async remoteFiles() {
    const items=[]; let after=null; const seen=new Set();
    do { this.assertOpen(); const {data}=await this.api.get(this.path()+(after?'?after='+encodeURIComponent(after):''),this.config);
      items.push(...(data.items||[])); after=data.next_after||null;
      if(after&&seen.has(after))throw new Error('Private file inventory did not advance.'); if(after)seen.add(after);
    } while(after); this.assertOpen(); return items;
  }
  path(id = '') { return `/recovery-drafts/${this.draftId}/attachments${id ? '/' + id : ''}`; }
  async encrypt(id, part, bytes) {
    this.assertOpen(); const iv = crypto.getRandomValues(new Uint8Array(12));
    const result = await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: aad(this.draftId,id,part) }, this.key, bytes);
    this.assertOpen(); return { nonce_b64: encode(iv), ciphertext_b64: encode(new Uint8Array(result)) };
  }
  async decrypt(id, part, encrypted) {
    this.assertOpen(); const result = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: decode(encrypted.nonce_b64), additionalData: aad(this.draftId,id,part) }, this.key, decode(encrypted.ciphertext_b64));
    this.assertOpen(); return new Uint8Array(result);
  }
  async preserve(file) {
    this.assertOpen();
    if (file.size > 20 * 1024 * 1024) throw new Error('Private attachment recovery supports files up to 20 MiB. Keep this file available separately.');
    const id = crypto.randomUUID(), bytes = new Uint8Array(await file.arrayBuffer());
    try {
    const metadata = { name: file.name, type: file.type, size: file.size, sha256: await hash(bytes), chunks: Math.max(1,Math.ceil(file.size/PRIVATE_ATTACHMENT_CHUNK)) };
    const encrypted = { id: `${this.draftId}:${id}`, draft_id: this.draftId, attachment_id: id, manifest: await this.encrypt(id,'manifest',new TextEncoder().encode(JSON.stringify(metadata))), chunks: [], acknowledged: false };
    for (let i=0;i<metadata.chunks;i++) encrypted.chunks.push(await this.encrypt(id,String(i),bytes.slice(i*PRIVATE_ATTACHMENT_CHUNK,(i+1)*PRIVATE_ATTACHMENT_CHUNK)));
    bytes.fill(0); this.assertOpen(); await this.journal.put(encrypted); this.assertOpen();
    try { await this.mirror(encrypted); } catch (error) { this.rejectRevocation(error); return { attachment_id:id, ...metadata, state:'device_only', warning:error.message }; }
    return { attachment_id:id, ...metadata, state:'ready' };
    } finally { bytes.fill(0); }
  }
  async mirror(row) {
    this.assertOpen(); await this.api.put(this.path(row.attachment_id),row.manifest,this.config);
    for(let i=0;i<row.chunks.length;i++) { this.assertOpen(); await this.api.put(this.path(row.attachment_id)+`/chunks/${i}`,row.chunks[i],this.config); }
    this.assertOpen(); await this.api.post(this.path(row.attachment_id)+'/complete',{},this.config);
    this.assertOpen(); await this.journal.put({ ...row, acknowledged:true });
  }
  async list() {
    this.assertOpen();
    const local = await this.journal.list(this.draftId); this.assertOpen();
    let remote = [], online = true;
    try { remote = await this.remoteFiles(); } catch (error) { this.rejectRevocation(error); if(error?.response)throw error; online = false; }
    this.assertOpen(); const terminal=new Set();
    for(const item of remote) if(item.state==='discarded'||item.consumed){
      terminal.add(item.attachment_id);
      const retained=local.find(row=>row.attachment_id===item.attachment_id);
      // Only an authenticated exact immutable file tombstone removes bytes.
      if(item.state==='discarded'&&retained&&JSON.stringify(retained.manifest)===JSON.stringify(item.manifest))await this.journal.remove(retained.id);
    }
    const merged = new Map(remote.filter(x=>!terminal.has(x.attachment_id)).map(x => [x.attachment_id,x]));
    for(const row of local) if(!terminal.has(row.attachment_id)&&!merged.has(row.attachment_id)) merged.set(row.attachment_id,{...row,state:row.acknowledged?'ready':'device_only'});
    const output = [];
    for(const row of merged.values()) {
      const bytes = await this.decrypt(row.attachment_id,'manifest',row.manifest);
      try { output.push({attachment_id:row.attachment_id,...JSON.parse(new TextDecoder().decode(bytes)),state:row.state,offline:!online}); } finally { bytes.fill(0); }
    }
    // FF-28-R010 PR 1: an empty list read offline isn't an empty account list; say so even when no row carries it.
    this.listedOffline = !online;
    return output;
  }
  async restore(id) {
    this.assertOpen(); const locals=await this.journal.list(this.draftId); this.assertOpen();
    let row=locals.find(x=>x.attachment_id===id);
    if(!row) {
      const list=await this.remoteFiles(); this.assertOpen(); const item=list.find(x=>x.attachment_id===id);
      if(!item) throw new Error('The private file is unavailable.');
      row={...item,id:`${this.draftId}:${id}`,draft_id:this.draftId,chunks:[],acknowledged:item.state==='ready'};
      for(let i=0;i<item.chunk_count;i++) { this.assertOpen(); row.chunks.push((await this.api.get(this.path(id)+`/chunks/${i}`,this.config)).data); }
      this.assertOpen(); await this.journal.put(row);
    }
    const metadataBytes=await this.decrypt(id,'manifest',row.manifest); const metadata=JSON.parse(new TextDecoder().decode(metadataBytes)); metadataBytes.fill(0);
    const bytes=new Uint8Array(metadata.size); let offset=0;
    for(let i=0;i<row.chunks.length;i++) { const chunk=await this.decrypt(id,String(i),row.chunks[i]); bytes.set(chunk,offset); offset+=chunk.length; chunk.fill(0); }
    if(offset!==metadata.size || await hash(bytes)!==metadata.sha256) { bytes.fill(0); throw new Error('The recovered file failed its original checksum.'); }
    this.assertOpen(); const file=new File([bytes],metadata.name,{type:metadata.type}); bytes.fill(0); return file;
  }
  async sync() { this.assertOpen(); for(const row of await this.journal.list(this.draftId)) if(!row.acknowledged) await this.mirror(row); return this.list(); }
  async messageAttachment(id) { this.assertOpen(); await this.sync(); const {data}=await this.api.post(this.path(id)+'/message-attachment',{},this.config); this.assertOpen(); return data; }
  async reference(id,purpose,targetId) { this.assertOpen(); await this.sync(); const {data}=await this.api.post(this.path(id)+'/reference',{purpose,target_id:targetId},this.config); this.assertOpen(); return data; }
  async discard(id) {
    this.assertOpen(); const {data}=await this.api.delete(this.path(id),this.config); this.assertOpen();
    if(data.attachment_id!==id || data.discarded!==true) throw new Error('Private file removal was not acknowledged.');
    await this.journal.remove(`${this.draftId}:${id}`); return this.list();
  }
}
