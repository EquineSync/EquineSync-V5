import fs from 'fs';
import path from 'path';
import {parse} from '@babel/parser';
import { OWNER_HORSE_LIST_ROLES, OWNER_HORSE_ROLES } from './permissions';
// Configuration proof only: no actual App/server/auth execution is claimed.
test('all six purpose route configurations remain owner-only and use literal allowlisted props',()=>{
 expect(OWNER_HORSE_ROLES).toEqual(['horse_owner']);
 expect(OWNER_HORSE_LIST_ROLES).toEqual(['horse_owner','rider']);   // the list alone: a rider's own horses, by the server
 const source=fs.readFileSync(path.join(__dirname,'../App.js'),'utf8');
 const tree=parse(source,{sourceType:'module',plugins:['jsx']});const routes=[];
 function visit(node){if(!node||typeof node!=='object')return;
  if(node.type==='JSXElement'&&node.openingElement.name.name==='Route'){
   const attrs=node.openingElement.attributes;const p=attrs.find(a=>a.name?.name==='path')?.value?.value;
   if(/^\/my-horses\/(training|health|requests)(\/:horseId)?$/.test(p||''))routes.push({p,element:attrs.find(a=>a.name?.name==='element').value.expression});
  }
  Object.values(node).forEach(value=>Array.isArray(value)?value.forEach(visit):visit(value));
 }visit(tree);
 const permissionsImport=tree.program.body.find(node=>node.type==='ImportDeclaration' && node.source.value==='./lib/permissions');
 expect(permissionsImport?.specifiers.some(node=>node.type==='ImportSpecifier' && node.imported.name==='OWNER_HORSE_ROLES' && node.local.name==='OWNER_HORSE_ROLES')).toBe(true);
 expect(routes).toHaveLength(6);
 for(const {p,element} of routes){expect(element.callee.name).toBe('permit');expect(element.arguments[1]).toMatchObject({type:'Identifier',name:'OWNER_HORSE_ROLES'});
  const component=element.arguments[0].openingElement;expect(component.name.name).toBe(p.endsWith('/:horseId')?'OwnerCareLedger':'OwnerHorses');
  expect(component.attributes.find(a=>a.name?.name==='purpose').value.value).toBe(p.split('/')[2]);
 }
});
