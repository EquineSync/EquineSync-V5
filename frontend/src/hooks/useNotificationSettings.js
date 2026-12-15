import {useCallback,useEffect,useRef,useState} from 'react';
import {api} from '../lib/api';
import useWorkspaceEditor from './useWorkspaceEditor';

export default function useNotificationSettings({adapter,url,defaults,label,fromServer=data=>data,onRead,loadAfterSource=false,recoveryDraftId}){
 const [form,setRaw]=useState(defaults),[loaded,setLoaded]=useState(false),[loadError,setLoadError]=useState('');
 const edited=useRef(false),live=useRef(null),sequence=useRef(0),defaultsRef=useRef(defaults),fromServerRef=useRef(fromServer),onReadRef=useRef(onRead);
 onReadRef.current=onRead;
 const setForm=value=>{edited.current=true;setRaw(value);};
 const load=useCallback(async()=>{const editor=live.current;if(!editor||editor.locked)return;const current=editor.capture(),attempt=++sequence.current;
  try{const {data}=await api.get(url,editor.requestConfig);if(!current()||attempt!==sequence.current)return;
   onReadRef.current?.(data);
   const read=fromServerRef.current(data);if(!edited.current)setRaw(Object.fromEntries(Object.entries(defaultsRef.current).map(([key,value])=>[key,read?.[key]??value])));
   setLoaded(true);setLoadError('');
  }catch{if(current()&&attempt===sequence.current)setLoadError('Current settings could not be loaded. Your private input remains available.');}
 },[url]);
 const editor=useWorkspaceEditor({adapter,form,setForm:setRaw,emptyForm:defaults,label,dirty:edited.current,recoveryDraftId,
  onRestore:()=>{edited.current=true;setLoaded(true);},onLock:()=>{edited.current=false;setLoaded(false);sequence.current+=1;},
  onSuccess:async()=>{edited.current=false;await load();},onDiscard:()=>{edited.current=false;load();}});
 live.current=editor;
 // A later policy read can cause a stale-version refusal. An earlier policy
 // read could show old values alongside a newer version and allow overwriting.
 const canLoad=!loadAfterSource||editor.sourceLoaded;
 useEffect(()=>{if(canLoad)load();},[canLoad,load]);
 return {form,setForm,loaded,loadError,editor,reload:load};
}
