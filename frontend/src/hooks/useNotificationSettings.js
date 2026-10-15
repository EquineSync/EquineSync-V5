import {useCallback,useEffect,useRef,useState} from 'react';
import {api} from '../lib/api';
import useWorkspaceEditor from './useWorkspaceEditor';

export default function useNotificationSettings({adapter,url,defaults,label}){
 const [form,setRaw]=useState(defaults),[loaded,setLoaded]=useState(false),[loadError,setLoadError]=useState('');
 const edited=useRef(false),live=useRef(null),sequence=useRef(0),defaultsRef=useRef(defaults);
 const setForm=value=>{edited.current=true;setRaw(value);};
 const load=useCallback(async()=>{const editor=live.current;if(!editor||editor.locked)return;const current=editor.capture(),attempt=++sequence.current;
  try{const {data}=await api.get(url,editor.requestConfig);if(!current()||attempt!==sequence.current)return;
   if(!edited.current)setRaw(Object.fromEntries(Object.entries(defaultsRef.current).map(([key,value])=>[key,data?.[key]??value])));
   setLoaded(true);setLoadError('');
  }catch{if(current()&&attempt===sequence.current)setLoadError('Current settings could not be loaded. Your private input remains available.');}
 },[url]);
 const editor=useWorkspaceEditor({adapter,form,setForm:setRaw,emptyForm:defaults,label,dirty:edited.current,
  onRestore:()=>{edited.current=true;setLoaded(true);},onLock:()=>{edited.current=false;setLoaded(false);sequence.current+=1;},
  onSuccess:async()=>{edited.current=false;await load();},onDiscard:()=>{edited.current=false;load();}});
 live.current=editor;useEffect(()=>{load();},[load]);
 return {form,setForm,loaded,loadError,editor,reload:load};
}
