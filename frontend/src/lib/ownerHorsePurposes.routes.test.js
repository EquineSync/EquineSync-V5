import fs from 'fs';
import path from 'path';
import {parse} from '@babel/parser';
// Configuration proof only: no actual App/server/auth execution is claimed.
test('all six purpose route configurations remain owner-only and use literal allowlisted props',()=>{
 const source=fs.readFileSync(path.join(__dirname,'../App.js'),'utf8');
 const tree=parse(source,{sourceType:'module',plugins:['jsx']});const routes=[];
 function visit(node){if(!node||typeof node!=='object')return;
  if(node.type==='JSXElement'&&node.openingElement.name.name==='Route'){
   const attrs=node.openingElement.attributes;const p=attrs.find(a=>a.name?.name==='path')?.value?.value;
   if(/^\/my-horses\/(training|health|requests)(\/:horseId)?$/.test(p||''))routes.push({p,element:attrs.find(a=>a.name?.name==='element').value.expression});
  }
  Object.values(node).forEach(value=>Array.isArray(value)?value.forEach(visit):visit(value));
 }visit(tree);
 expect(routes).toHaveLength(6);
 for(const {p,element} of routes){expect(element.callee.name).toBe('permit');expect(element.arguments[1].elements.map(n=>n.value)).toEqual(['horse_owner']);
  const component=element.arguments[0].openingElement;expect(component.name.name).toBe(p.endsWith('/:horseId')?'OwnerCareLedger':'OwnerHorses');
  expect(component.attributes.find(a=>a.name?.name==='purpose').value.value).toBe(p.split('/')[2]);
 }
});
