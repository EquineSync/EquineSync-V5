import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, activeBarn } from '../lib/api';
import { useAuth } from '../context/AuthContext';
import { Card, PageHeader } from '../components/Primitives';
import PrivateCustodyControls from '../components/PrivateCustodyControls';
import { canSetBarnClock } from '../lib/barnZones';
import { createDraftJournal } from '../lib/protectedDraftJournal';
import { registerRecoveryLifecycle } from '../lib/recoveryLifecycle';

// Each draft's name, here and on Today's "Continue Where You Left Off" list (FF-39-R001).
export const privateDraftLabel = (adapter, subject) => adapter === 'engine_turnout' ? 'Turnout record' : adapter === 'care_hay_assignment' ? 'Hay instruction' : adapter === 'onboarding_barn' ? 'Facility profile'
  : adapter === 'onboarding_staff' ? 'Team invitations'
    : adapter === 'onboarding_csv' ? `${(subject || 'Records').replace(/_/g, ' ')} CSV import`
      : adapter.startsWith('onboarding_') ? `${(subject || 'Facility').replace(/[_-]/g, ' ')} setup`
        : adapter.replace(/^role_profile_/, '').replace(/_/g, ' ');
export const privateDraftHome = (adapter, subject, record, role) => {
  const encoded = encodeURIComponent(subject || ''), target = record ? `&record=${encodeURIComponent(record)}` : '';
  if (adapter === 'engine_turnout') return subject && record ? `/turnout?recoverTask=${encoded}&recoverSource=${encodeURIComponent(record)}` : '/turnout';
  const horseHome = ["horse_owner", "parent", "rider"].includes(role) ? `/owner/horses/${encoded}` : `/horses/${encoded}`;
  if (adapter.startsWith('care_editor_')) {
    const name = adapter.slice('care_editor_'.length);
    if (['barn_create','barn_join'].includes(name)) return '/barn-access';
    if (name === 'barn_join_review') return '/settings';
    if (['horse_move','horse_move_action'].includes(name)) return '/horse-moves';
    if (name === 'access_guardian') return `/settings?student=${encoded}`;
    if (name === 'access_contact') return `/dashboard/guardian?student=${encoded}`;
    if (name === 'access_contact_selection') return '/dashboard/guardian';
    if (name === 'access_report_close') return `/incidents?report=${encoded}`;
    if (name === 'access_report') return '/incidents';
    if (name === 'access_ledger') return `${horseHome}?tab=ledger`;
    if (name === 'access_lease') return `${horseHome}?tab=leasee`;
    if (name.startsWith('access_')) return '/settings';
    if (name === 'visibility_template') return '/horses?careDraft=visibility_template';
    if (name === 'incident') return `/incidents?incidentId=${encoded}`;
    if (name === 'miss') return `/today?missId=${encoded}`;
    if (name === 'task_evidence') return `/today?taskId=${encoded}`;
    if (name.startsWith('community_')) return `/community-help?careDraft=${name}${target}`;
    if (['transfer','emergency'].includes(name)) return `/owner/horses/${encoded}?careDraft=${name}${target}`;
    const tab = ['passport','correction','reconcile'].includes(name) ? 'identity' : name.startsWith('stall_') ? 'overview' : 'care';
    return `${horseHome}?tab=${tab}&careDraft=${name}${target}`;
  }
  if (adapter === 'care_hay_assignment') return `${horseHome}?tab=feed&careDraft=hay_instruction${target}`;   // FF-08-R010
  if (adapter === 'medication_order') return `/horses/${encoded}?tab=medications&careDraft=medication_order`;   // FF-10-R010
  if (adapter.startsWith("admin_")) return adapter === "admin_emergency_access_editor" ? "/admin/portal/emergency-access" : adapter === "admin_assist_editor" ? "/admin/portal/assist" : adapter === "admin_support_editor" ? `/admin/portal/support?ticket=${encoded}` : adapter.startsWith("admin_facility_") ? `/admin/portal/facilities?facility=${encoded}` : `/admin/portal/users?user=${encoded}&action=${encodeURIComponent(record || "")}`;
  if (adapter.startsWith("provider_") && adapter.endsWith("_editor")) return "/dashboard/service-provider";
  if (adapter.startsWith('document_editor_')) return adapter === 'document_editor_scan' ? '/mobile-readiness' : `${horseHome}?tab=care`;
  const quickHomes = {
    owner:"/owners", rider:"/riders", horse:"/horses", incident:"/incidents", inventory:"/inventory", lesson:"/lessons", training:"/training",
    document_template:"/forms-signatures", document_request:"/forms-signatures", staff_scheduling:"/staff", farrier_history:"/health-care-logs", medication_logs:"/health-care-logs", injury_tracking:"/health-care-logs",
    offline_sync:"/mobile-readiness", document_scans:"/mobile-readiness", qr_horse_id:"/mobile-readiness",
  };
  const quickPages = new Set(["arena_schedule", "competitions", "emergency_contacts", "emergency_workflows", "equipment", "expenses", "forms_signatures", "handoff_reports", "health_documents", "health_reminders", "integrations", "pasture_schedule", "payments", "recurring_billing", "ride_gps", "stall_map", "time_clock", "training_plans", "waitlist", "weight_trends"]);
  if (adapter.startsWith("quick_add_")) { const name=adapter.slice(10); return quickHomes[name] || (quickPages.has(name) ? `/${name.replace(/_/g,"-")}` : null); }
  if (adapter === 'workspace_module') return `/${encoded}`;
  if (adapter.startsWith('workspace_invite')) return '/add-people';
  if (['trainer_package','trainer_package_refund'].includes(adapter)) return '/billing';
  if (adapter === 'provider_finance') return '/service-provider/invoices';
  if (adapter === 'lesson_action' || adapter === 'lesson_completion') return '/lessons';
  if (adapter === 'training_action') return '/training';
  if (adapter === 'paperwork_renewal') return '/settings#paperwork-renewal';
  if (adapter === 'rider_financial_identity') return '/riders';
  if (adapter === 'trainer_financial_operations') return '/billing/trainer-agreements';
  if (adapter === 'trainer_legacy_binding') return `/billing/trainer-agreements?legacyProgram=${encoded}`;
  if (['financial_reconciliation','financial_disclosure','finance_catalog','finance_recurring'].includes(adapter)) return '/billing';
  if (adapter === 'onboarding_operations' && subject === 'location-share') return '/barn-locations';
  if (adapter === 'onboarding_operations' && subject === 'arena-share') return '/arena-schedule';
  if (adapter === 'onboarding_csv') return `/settings/import?kind=${encodeURIComponent(subject || '')}`;
  const setupStep = adapter === 'onboarding_barn' ? 'barn' : adapter === 'onboarding_staff' ? 'staff'
    : adapter === 'onboarding_operations' ? 'operations_setup'
      : ['onboarding_crud', 'onboarding_records'].includes(adapter) ? subject : null;
  if (setupStep) return `/setup/facility?step=${encodeURIComponent(setupStep)}`;
  return adapter.startsWith('role_profile_') ? `/role-intake/${adapter.replace('role_profile_', '').replace(/_/g, '-')}` : adapter === 'support_ticket' ? '/support' : adapter.startsWith('ai_') ? '/ai-automation' : adapter.startsWith('invoice_') ? '/billing' : adapter === 'trainer_billing_binding' ? '/billing/trainer-agreements' : adapter.startsWith('billing_') ? '/billing/responsibilities' : null;
};
// What a draft's link carries to its form: a paperwork renewal draft of this barn names itself, so the form opens it.
export const privateDraftLinkState = (row, actor, barn) => row.adapter === 'paperwork_renewal' && row.state === 'active'
  && row.subject_id === barn ? { paperworkDraft: { id: row.draft_id, actor, barn } } : undefined;

export default function PrivateDrafts() {
  const { user } = useAuth();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  return <DraftList key={JSON.stringify([user?.id, barn, user?.role])} user={user} barn={barn} />;
}
function DraftList({ user, barn }) {
  const [kind, setKind] = useState('active'), [rows, setRows] = useState([]), [cursor, setCursor] = useState(null);
  const [deviceRows, setDeviceRows] = useState([]);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [confirmed, setConfirmed] = useState(null), [locked, setLocked] = useState(false);
  // A way out of a draft that locks its form (the lead on #1700, 18 Dec): Discard asks once, then uses the existing
  // DELETE /recovery-drafts/{id} as the server allows it. While an action is held or being sent the server refuses,
  // and the row says so in the server's own words, with Discard off but still reachable, so the reason is heard.
  const [discarding, setDiscarding] = useState(null), [held, setHeld] = useState({});
  const [noticeFocus, setNoticeFocus] = useState(0);
  const keepButton = useRef(null), discardButtons = useRef({}), returnFocus = useRef(null), noticeLine = useRef(null);
  useEffect(() => {
    if (discarding) keepButton.current?.focus();
    else if (returnFocus.current) { discardButtons.current[returnFocus.current]?.focus(); returnFocus.current = null; }
  }, [discarding]);
  useEffect(() => { if (noticeFocus) noticeLine.current?.focus(); }, [noticeFocus]);
  const generation = useRef(0), inFlight = useRef(false);
  const config = { _expectedUser: user?.id, _expectedBarn: barn };
  useEffect(() => {
    const remove = registerRecoveryLifecycle({ seal: async () => { generation.current += 1; setRows([]); setDeviceRows([]); setCursor(null); setConfirmed(null); setNotice(''); setLocked(true); return true; } });
    return () => { generation.current += 1; remove(); };
  }, []);
  const load = async (after = null) => {
    const attempt = ++generation.current;
    setBusy(true); setError(''); setConfirmed(null);
    // A fresh read asks the server again: a held reason or an open question is for the list as it was.
    if (!after) { setDeviceRows([]); setDiscarding(null); setHeld({}); }
    try {
      const { data } = await api.get('/recovery-drafts/catalogue', { ...config, params: { state: kind, ...(after ? { after } : {}) } });
      if (attempt !== generation.current) return;
      setRows((previous) => after ? [...previous, ...(data.items || [])] : data.items || []); setCursor(data.next_after || null);
    } catch { if (attempt === generation.current) setError('Private drafts could not be loaded. Your stored input has not been removed.'); }
    finally { if (attempt === generation.current) setBusy(false); }
  };
  useEffect(() => { setRows([]); setCursor(null); setNotice(''); load(); /* scoped remount controls identity */
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kind]);
  const findOnDevice = async () => {
    if (locked || busy || inFlight.current || !user?.id || !barn) return;
    const attempt = ++generation.current;
    const current = () => attempt === generation.current;
    inFlight.current = true;
    setBusy(true); setError(''); setNotice(''); setConfirmed(null); setDeviceRows([]);
    try {
      // Match local ciphertext IDs to currently authorized account metadata.
      const journal = createDraftJournal();
      const localIds = new Set(await journal.draftIds());
      const found = [];
      let after = null;
      while (localIds.size && current()) {
        const { data } = await api.get('/recovery-drafts', {
          ...config, params: { adapter: 'paperwork_renewal', subject_id: barn, ...(after ? { after } : {}) },
        });
        if (!current()) return;
        for (const draft of data.drafts || []) {
          if (!current()) return;
          if (draft.subject_id !== barn || !localIds.delete(draft.draft_id)) continue;
          const copies = await journal.list(draft.draft_id);
          if (copies.some(copy => !copy.acknowledged && !copy.completed && !copy.conflict_archive)) {
            found.push({ ...draft, adapter: 'paperwork_renewal', state: 'active', can_export: false });
          }
        }
        if (!data.has_more || !data.next_after || data.next_after === after) break;
        after = data.next_after;
      }
      if (!current()) return;
      setDeviceRows(found);
      if (!found.length) setNotice('No paperwork renewal drafts found on this device.');
    } catch {
      if (current()) setError('Paperwork renewal drafts on this device could not be checked. Try again.');
    } finally {
      inFlight.current = false;
      if (current()) setBusy(false);
    }
  };
  const act = async (row, action) => {
    if (locked || inFlight.current || busy || (action === 'restore' && confirmed !== row.draft_id)) return;
    if (action === 'discard' && (discarding !== row.draft_id || held[row.draft_id])) return;
    inFlight.current = true; setBusy(true); setError(''); const attempt = generation.current;
    try {
      if (action === 'export') {
        const { data } = await api.get(`/recovery-drafts/${row.draft_id}/export`, config);
        if (attempt !== generation.current) return;
        const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
        const link = document.createElement('a'); link.href = url; link.download = `private-draft-${row.draft_id}.json`; link.click(); URL.revokeObjectURL(url);
        setNotice('Your private draft was exported. No official action was submitted.');
      } else if (action === 'discard') {
        const params = { expected_revision: row.revision };
        await api.delete(`/recovery-drafts/${row.draft_id}`, { ...config, params });
        if (attempt !== generation.current) return;
        // The notice promises nothing more: the page already says discarded drafts can be restored within 30 days,
        // and each discarded row shows its recovery window.
        setDiscarding(null); setNotice('Draft discarded.'); setNoticeFocus((n) => n + 1);
        setRows((previous) => previous.filter((r) => r.draft_id !== row.draft_id));
      } else {
        await api.post(`/recovery-drafts/${row.draft_id}/restore`, { expected_revision: row.revision }, config);
        if (attempt !== generation.current) return;
        setNotice('Draft restored. Return to its original editor to review it before submitting.'); setConfirmed(null);
        setRows((previous) => previous.filter((r) => r.draft_id !== row.draft_id));
      }
    } catch (e) {
      if (attempt !== generation.current) return;
      const detail = e?.response?.data?.detail;
      if (action === 'discard') { returnFocus.current = row.draft_id; setDiscarding(null); }
      if (action === 'discard' && detail?.code === 'recovery_submission_unresolved') {
        setHeld((previous) => ({ ...previous, [row.draft_id]: detail.message }));
      }
      else if (action === 'discard' && detail?.code === 'recovery_conflict') {
        setError(`${detail.message} Refresh the list before trying again.`);
      }
      else setError(detail?.message || 'The result could not be confirmed. Refresh the list before trying again.');
    } finally { inFlight.current = false; if (attempt === generation.current) setBusy(false); }
  };
  const visibleRows = kind === 'active'
    ? [...rows, ...deviceRows.filter(device => !rows.some(row => row.draft_id === device.draft_id))]
    : rows;
  return <div data-testid="private-drafts-page">
    <PageHeader eyebrow="Your Account" title="Private Drafts" subtitle="Review your account-saved input for this facility. Restoring a draft does not submit it." />
    <Card className="mt-4">
      <p className="text-sm">Only drafts your current access permits are listed. Discarded drafts can be restored within 30 days. Device-only changes and conflicting copies may need review in their original editor.</p>
      {locked ? <p role="status">Sign in again to review your private drafts.</p> : <>
        <label className="block mt-4">Draft state <select aria-label="Draft state" value={kind} disabled={busy} onChange={(e) => setKind(e.target.value)} className="ml-2 border rounded p-2"><option value="active">Active</option><option value="discarded">Discarded</option></select></label>
        <button className="btn-secondary mt-3" disabled={busy} onClick={() => load()}>Refresh Drafts</button>
        {kind === 'active' && (canSetBarnClock(user) || activeBarn?.get?.()) &&
          <button type="button" className="btn-secondary mt-3" disabled={busy} onClick={findOnDevice}>Find Paperwork Drafts on This Device</button>}
        {busy && <p role="status">Loading private drafts…</p>}
        {error && <p role="alert" className="mt-3">{error}</p>}
        {notice && <p role="status" className="mt-3" ref={noticeLine} tabIndex={-1}>{notice}</p>}
        {!busy && !error && !visibleRows.length && <p className="mt-4">No accessible {kind} drafts on this page.</p>}
        <ul className="mt-4 space-y-4">{visibleRows.map((row) => <li key={row.draft_id} className="border rounded-xl p-4">
          <h2 className="capitalize font-semibold">{privateDraftLabel(row.adapter, row.subject_id)}</h2>
          <p className="text-sm">Last saved: {row.updated_at ? new Date(row.updated_at).toLocaleString() : 'No account snapshot yet'}</p>
          {row.state === 'discarded' && row.restore_until && <p className="text-sm">Recovery window ends: {new Date(row.restore_until).toLocaleDateString()}</p>}
          <div className="flex flex-wrap gap-3 mt-3"><button className="btn-secondary" disabled={busy || row.can_export === false} onClick={() => act(row, 'export')}>Export Private Draft</button>{privateDraftHome(row.adapter, row.subject_id, row.record_id, user?.role) && <Link className="underline py-2" to={privateDraftHome(row.adapter, row.subject_id, row.record_id, user?.role)}
            state={privateDraftLinkState(row, user?.id, barn)}>Open Editor</Link>}</div>
          {row.state === 'active' && typeof row.revision === 'number' && <div className="mt-3">
            {discarding === row.draft_id
              ? <div role="group" aria-labelledby={`discard-question-${row.draft_id}`}>
                <p id={`discard-question-${row.draft_id}`}>Discard this draft? It moves to your discarded drafts.</p>
                <div className="flex gap-3 mt-2">
                  <button className="btn-primary" disabled={busy} onClick={() => act(row, 'discard')}>Discard</button>
                  <button className="btn-secondary" ref={keepButton} disabled={busy}
                    onClick={() => { returnFocus.current = row.draft_id; setDiscarding(null); }}>Keep</button>
                </div></div>
              : <button className="btn-secondary aria-disabled:opacity-50 aria-disabled:cursor-not-allowed"
                  disabled={busy} ref={(element) => { discardButtons.current[row.draft_id] = element; }}
                  aria-disabled={held[row.draft_id] ? 'true' : undefined}
                  aria-describedby={held[row.draft_id] ? `discard-held-${row.draft_id}` : undefined}
                  onClick={() => { if (!held[row.draft_id]) setDiscarding(row.draft_id); }}>Discard Draft</button>}
            {held[row.draft_id] && <p id={`discard-held-${row.draft_id}`} role="status" className="text-sm mt-2">
              {held[row.draft_id]}</p>}
          </div>}
          {row.can_restore && <div className="mt-3"><label className="flex gap-2"><input type="checkbox" checked={confirmed === row.draft_id} disabled={busy} onChange={(e) => setConfirmed(e.target.checked ? row.draft_id : null)} />Restore this discarded draft for review.</label><button className="btn-primary mt-2" disabled={busy || confirmed !== row.draft_id} onClick={() => act(row, 'restore')}>Restore Draft</button></div>}
        </li>)}</ul>
        {cursor && <button className="btn-secondary mt-4" disabled={busy} onClick={() => load(cursor)}>Load More Drafts</button>}
      </>}
    </Card>
    {!locked && <PrivateCustodyControls />}
  </div>;
}
