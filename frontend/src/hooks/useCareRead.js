import {useCallback,useRef} from 'react';
import {api} from '../lib/api';
import {useOperationalContext} from './useOperationalRecovery';
export default function useCareRead(onLock,subject=null){
  const scope=useOperationalContext(onLock);const live=useRef({scope,subject});live.current={scope,subject};
  return useCallback(async(path,config={})=>{const {scope:active,subject:captured}=live.current;const current=active.capture();if(active.locked)throw new Error('The current account changed.');const result=await api.get(path,{...config,...active.requestConfig});if(!current()||captured!==live.current.subject)throw new Error('The current record changed.');return result;},[]);
}
