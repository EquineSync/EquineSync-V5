// Reviewer observations at bddc715. These tests PASS when the reported defects reproduce.
// Real AuthProvider + AdminLogin + AdminLayout/router, fake API shaped like /auth/me.
import React from 'react';
import { render, screen, waitFor, cleanup } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';

let mockIdentity = null;
jest.mock('SRC/lib/api', () => ({
 api: {get: jest.fn(), post: jest.fn(), interceptors: {response: {use: jest.fn(() => 1),eject: jest.fn()}}},
 tokens: {getAccess: () => 'synthetic-existing-access',getRefresh: () => 'synthetic-refresh',clear:jest.fn(),set:jest.fn()},
 activeBarn:{get:()=>null,clear:jest.fn()},
 sessionIdentity:{set:(u)=>{mockIdentity=u},get:()=>mockIdentity,version:()=>1,
 beginValidation:()=>({}),validationCurrent:()=>true,credentialsCurrent:()=>true,invalidate:jest.fn()},
 SESSION_INVALIDATED_EVENT:'equine:session-invalidated', parseDate:(s)=>new Date(s)
}));
jest.mock('SRC/lib/writeQueue',()=>({setWriteQueueContext:jest.fn()}));
jest.mock('SRC/lib/recoveryLifecycle',()=>({requestRecoveryLeave:fn=>fn(),sealRecovery:()=>Promise.resolve(true)}));
jest.mock('SRC/native/pushRegistration',()=>({disableNativePush:jest.fn(),registerNativePush:jest.fn()}));
jest.mock('SRC/native/storeBilling',()=>({configureStoreBilling:jest.fn(),logOutStoreBilling:jest.fn()}));
jest.mock('SRC/lib/analytics',()=>({EVENTS:{},resetAnalytics:jest.fn(),setRoleContext:jest.fn(),track:jest.fn()}));
jest.mock('SRC/pages/admin/AdminSidebar',()=>()=> <nav/>);
jest.mock('SRC/pages/admin/AdminTopbar',()=>()=> <header/>);
jest.mock('sonner',()=>({toast:{success:jest.fn(),error:jest.fn()}}));
import {api} from 'SRC/lib/api';
import {AuthProvider} from 'SRC/context/AuthContext';
import AdminLayout from 'SRC/pages/admin/AdminLayout';
import AdminLogin from 'SRC/pages/admin/AdminLogin';
import MfaCard from 'SRC/components/MfaCard';
const platform = {id:'review-user',role:'horse_owner',platform_role:'super_admin',email:'review@example.invalid'};
const mount = (entry) => render(<AuthProvider><MemoryRouter initialEntries={[entry]}><Routes>
 <Route path='/admin/portal/login' element={<AdminLogin/>}/>
 <Route path='/admin/portal' element={<AdminLayout/>}><Route path='dashboard' element={<p>dashboard</p>}/></Route>
</Routes></MemoryRouter></AuthProvider>);
beforeEach(()=>{mockIdentity=null; api.get.mockReset();api.post.mockReset();});
afterEach(cleanup);

test.each(['expired_idle','expired_absolute','revoked','mfa_not_proven','no_session','no_verdict'])(
 'OBSERVED: Sign in again with %s restores same identity then bounces back without login form', async code => {
 const user = {...platform,privileged_session:{ok:false,code}};
 api.get.mockImplementation(url=>Promise.resolve({data:url==='/auth/me'?user:{enabled:true,recovery_codes_left:8}}));
 const oldPage = mount('/admin/portal/dashboard');
 expect(await screen.findByTestId('admin-session-ended')).toHaveAttribute('data-code',code);
 const target = screen.getByTestId('admin-session-ended-signin').getAttribute('href');
 expect(target).toBe('/admin/portal/login?redirect=%2Fadmin%2Fportal%2Fdashboard');
 oldPage.unmount(); // full-page <a> navigation preserves existing tokens
 mount(target);
 expect(await screen.findByTestId('admin-session-ended')).toHaveAttribute('data-code',code);
 expect(screen.queryByTestId('admin-login-form')).toBeNull();
 expect(api.get.mock.calls.filter(([url])=>url==='/auth/me')).toHaveLength(2);
 expect(api.post).not.toHaveBeenCalled();
});

test('OBSERVED: enrolment sign-in link also restores password session and returns to ended notice after factor enabled', async()=>{
 let user={...platform,privileged_session:{ok:false,code:'enrolment_required'}};
 api.get.mockImplementation(url=>Promise.resolve({data:url==='/auth/me'?user:{enabled:false,recovery_codes_left:0}}));
 const oldPage=mount('/admin/portal/dashboard');
 await screen.findByTestId('admin-enrolment-required');
 const target=screen.getByTestId('admin-enrolment-signin').getAttribute('href');
 // Matching server transition after first confirmation: factor enabled but this password-only session remains unproven.
 user={...platform,privileged_session:{ok:false,code:'mfa_not_proven'}};
 oldPage.unmount();mount(target);
 expect(await screen.findByTestId('admin-session-ended')).toHaveAttribute('data-code','mfa_not_proven');
 expect(screen.queryByTestId('admin-login-form')).toBeNull();
 expect(api.post).not.toHaveBeenCalled();
});

test('OBSERVED: enrolled account settings expose disable but no replacement enrollment action required by runbook A.3', async()=>{
 api.get.mockResolvedValue({data:{enabled:true,recovery_codes_left:7}});
 render(<MfaCard/>);
 expect(await screen.findByTestId('mfa-disable')).toBeInTheDocument();
 expect(screen.queryByTestId('mfa-enrol')).toBeNull();
 expect(screen.queryByTestId('mfa-enrol-form')).toBeNull();
 expect(screen.queryByRole('button',{name:/replace|enrol|enroll|start|turn on/i})).toBeNull();
});
