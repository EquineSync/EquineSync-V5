// The roles POST /tasks/{id}/reassign and GET /care/notice-configuration admit (core/barn_scope.BARN_LEAD_ROLES).
import {BARN_LEAD_ROLES,isBarnLead} from './barnLeads';

test('the lead roles are the server\'s four',()=>{
  expect(BARN_LEAD_ROLES).toEqual(['admin','barn_owner','barn_manager','trainer']);
});
// core/barn_scope.role_of reads str(role).strip().lower().
test.each([' trainer ','BARN_MANAGER','\tAdmin\n','Barn_Owner'])('a role stored with spaces or capitals (%j) still reads as a lead',(role)=>{
  expect(isBarnLead({role})).toBe(true);
});
test.each(['groom','working_student','horse_owner','parent','','barn manager',null,undefined])('%j is not a lead',(role)=>{
  expect(isBarnLead({role})).toBe(false);
});
test('no user is not a lead',()=>{
  expect(isBarnLead(null)).toBe(false);
  expect(isBarnLead(undefined)).toBe(false);
});
