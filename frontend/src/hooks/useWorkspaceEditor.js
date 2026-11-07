import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../lib/api';
import useRegisteredEditor from './useRegisteredEditor';

const SOURCE_UNCHECKED = 'The current record could not be checked. Keep this input and review the source before submitting.';

export default function useWorkspaceEditor(options) {
  const [baseVersion,setBaseVersion] = useState('');
  const [sourceError,setSourceError] = useState('');
  const [sourceReview,setSourceReview] = useState(null);
  // After a completed action the version is read before the page's onSuccess reloads its rows, so the base is never
  // newer than what is shown: a change landing between the two reads is refused as changed, never written over. If
  // onSuccess fails, the rows may not have reloaded, so the editor stays off until the next version read succeeds.
  const editor = useRegisteredEditor({...options, baseVersion, setBaseVersion, onSuccess: async (...args) => { await loadSource();
    try { await options.onSuccess?.(...args); } catch (failure) { setSourceError(SOURCE_UNCHECKED); throw failure; } }});
  const live = useRef(editor); live.current = editor;
  const sourceSeq = useRef(0);  // only the newest version read sets the base: an older answer arriving last can't
  const loadSource = useCallback(async (review = false) => {
    const currentEditor = live.current;
    if (currentEditor.locked) return false;
    const scope = currentEditor.capture();
    const seq = review === true ? null : ++sourceSeq.current;
    const current = () => scope() && (seq === null || seq === sourceSeq.current);
    try {
      const response = await api.get(`${options.routePrefix || ''}/editor-sources/${options.adapter}`, {...currentEditor.requestConfig, params:{...(review === true ? {review:true} : {}),subject_id:options.subjectId || currentEditor.barnId, ...(options.recordId ? {record_id:options.recordId} : {})}});
      if (!current()) return false;
      if (!response.data?.source_version) throw new Error('No source version');
      if(review===true) {if(!Array.isArray(response.data.review))throw new Error('Current values unavailable');setSourceReview(response.data);}
      else {setBaseVersion(response.data.source_version);setSourceReview(null);}
      setSourceError(''); return true;
    } catch { if(current()) setSourceError(SOURCE_UNCHECKED);return false; }
  }, [options.adapter,options.subjectId,options.recordId,options.routePrefix]);
  useEffect(() => { if (options.enabled !== false && editor.recovery.ready && !baseVersion) loadSource(); },[options.enabled,editor.recovery.ready,baseVersion,loadSource]);
  return {...editor,sourceError,sourceReview,refreshSource:loadSource,
    reviewSource:()=>loadSource(true),
    acceptReviewedSource:()=>{if(editor.locked || editor.pending || !sourceReview?.source_version)return;setBaseVersion(sourceReview.source_version);setSourceReview(null);setSourceError('');editor.setError('');options.onReviewAccepted?.();},disabled:editor.disabled || !baseVersion || Boolean(sourceError), execute:async(...args)=>!baseVersion||sourceError?null:editor.execute(...args)};
}
