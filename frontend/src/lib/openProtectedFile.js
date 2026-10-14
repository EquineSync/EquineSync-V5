import {api} from './api';
// The endpoint enforces current domain authority. Legacy signed reads and new
// encrypted-source byte reads share the same explicit download interaction.
export async function openProtectedFile(path,name,{requestConfig={},current=()=>true}={}){
 const response=await api.get(path,{...requestConfig,responseType:'blob'});if(!current())return false;
 if(response.data?.url){window.open(response.data.url,'_blank','noopener,noreferrer');return true;}
 if(response.data.type?.includes('application/json')){const data=JSON.parse(await response.data.text());if(!current())return false;window.open(data.url,'_blank','noopener,noreferrer');return true;}
 const url=URL.createObjectURL(response.data);const link=document.createElement('a');link.href=url;link.download=name||'document';link.click();URL.revokeObjectURL(url);return true;
}
