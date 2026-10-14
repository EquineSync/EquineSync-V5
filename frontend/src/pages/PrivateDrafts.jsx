import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, activeBarn } from '../lib/api';
import { useAuth } from '../context/AuthContext';
import { Card, PageHeader } from '../components/Primitives';
import { registerRecoveryLifecycle } from '../lib/recoveryLifecycle';

const label = (adapter, subject) => adapter === 'onboarding_barn' ? 'Facility profile'
  : adapter === 'onboarding_staff' ? 'Team invitations'
    : adapter === 'onboarding_csv' ? `${(subject || 'Records').replace(/_/g, ' ')} CSV import`
      : adapter.startsWith('onboarding_') ? `${(subject || 'Facility').replace(/[_-]/g, ' ')} setup`
        : adapter.replace(/^role_profile_/, '').replace(/_/g, ' ');
export const privateDraftHome = (adapter, subject) => {
  if (adapter === 'onboarding_csv') return `/settings/import?kind=${encodeURIComponent(subject || '')}`;
  const setupStep = adapter === 'onboarding_barn' ? 'barn' : adapter === 'onboarding_staff' ? 'staff'
    : adapter === 'onboarding_operations' ? 'operations_setup'
      : ['onboarding_crud', 'onboarding_records'].includes(adapter) ? subject : null;
  if (setupStep) return `/setup/facility?step=${encodeURIComponent(setupStep)}`;
  return adapter.startsWith('role_profile_') ? `/role-intake/${adapter.replace('role_profile_', '').replace(/_/g, '-')}` : adapter === 'support_ticket' ? '/support' : adapter.startsWith('ai_') ? '/ai-automation' : adapter.startsWith('invoice_') ? '/billing' : adapter === 'trainer_billing_binding' ? '/billing/trainer-agreements' : adapter.startsWith('billing_') ? '/billing/responsibilities' : null;
};

export default function PrivateDrafts() {
  const { user } = useAuth();
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id;
  return <DraftList key={JSON.stringify([user?.id, barn, user?.role])} user={user} barn={barn} />;
}
function DraftList({ user, barn }) {
  const [kind, setKind] = useState('active'), [rows, setRows] = useState([]), [cursor, setCursor] = useState(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [confirmed, setConfirmed] = useState(null), [locked, setLocked] = useState(false);
  const generation = useRef(0), inFlight = useRef(false);
  const config = { _expectedUser: user?.id, _expectedBarn: barn };
  useEffect(() => {
    const remove = registerRecoveryLifecycle({ seal: async () => { generation.current += 1; setRows([]); setCursor(null); setConfirmed(null); setNotice(''); setLocked(true); return true; } });
    return () => { generation.current += 1; remove(); };
  }, []);
  const load = async (after = null) => {
    const attempt = ++generation.current;
    setBusy(true); setError(''); setConfirmed(null);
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
  const act = async (row, action) => {
    if (locked || inFlight.current || busy || (action === 'restore' && confirmed !== row.draft_id)) return;
    inFlight.current = true; setBusy(true); setError(''); const attempt = generation.current;
    try {
      if (action === 'export') {
        const { data } = await api.get(`/recovery-drafts/${row.draft_id}/export`, config);
        if (attempt !== generation.current) return;
        const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
        const link = document.createElement('a'); link.href = url; link.download = `private-draft-${row.draft_id}.json`; link.click(); URL.revokeObjectURL(url);
        setNotice('Your private draft was exported. No official action was submitted.');
      } else {
        await api.post(`/recovery-drafts/${row.draft_id}/restore`, { expected_revision: row.revision }, config);
        if (attempt !== generation.current) return;
        setNotice('Draft restored. Return to its original editor to review it before submitting.'); setConfirmed(null);
        setRows((previous) => previous.filter((r) => r.draft_id !== row.draft_id));
      }
    } catch (e) {
      if (attempt === generation.current) { const detail = e?.response?.data?.detail; setError(detail?.message || 'The result could not be confirmed. Refresh the list before trying again.'); }
    } finally { inFlight.current = false; if (attempt === generation.current) setBusy(false); }
  };
  return <div data-testid="private-drafts-page">
    <PageHeader eyebrow="Your account" title="Private drafts" subtitle="Review your account-saved input for this facility. Restoring a draft does not submit it." />
    <Link className="underline" to="/account">Back to Account</Link>
    <Card className="mt-4">
      <p className="text-sm">Only drafts your current access permits are listed. Discarded drafts can be restored within 30 days. Device-only changes and conflicting copies may need review in their original editor.</p>
      {locked ? <p role="status">Sign in again to review your private drafts.</p> : <>
        <label className="block mt-4">Draft state <select aria-label="Draft state" value={kind} disabled={busy} onChange={(e) => setKind(e.target.value)} className="ml-2 border rounded p-2"><option value="active">Active</option><option value="discarded">Discarded</option></select></label>
        <button className="btn-secondary mt-3" disabled={busy} onClick={() => load()}>Refresh drafts</button>
        {busy && <p role="status">Loading private drafts…</p>}
        {error && <p role="alert" className="mt-3">{error}</p>}
        {notice && <p role="status" className="mt-3">{notice}</p>}
        {!busy && !error && !rows.length && <p className="mt-4">No accessible {kind} drafts on this page.</p>}
        <ul className="mt-4 space-y-4">{rows.map((row) => <li key={row.draft_id} className="border rounded-xl p-4">
          <h2 className="capitalize font-semibold">{label(row.adapter, row.subject_id)}</h2>
          <p className="text-sm">Last saved: {row.updated_at ? new Date(row.updated_at).toLocaleString() : 'No account snapshot yet'}</p>
          {row.state === 'discarded' && row.restore_until && <p className="text-sm">Recovery window ends: {new Date(row.restore_until).toLocaleDateString()}</p>}
          <div className="flex flex-wrap gap-3 mt-3"><button className="btn-secondary" disabled={busy || row.can_export === false} onClick={() => act(row, 'export')}>Export private draft</button>{privateDraftHome(row.adapter, row.subject_id) && <Link className="underline py-2" to={privateDraftHome(row.adapter, row.subject_id)}>Open editor</Link>}</div>
          {row.can_restore && <div className="mt-3"><label className="flex gap-2"><input type="checkbox" checked={confirmed === row.draft_id} disabled={busy} onChange={(e) => setConfirmed(e.target.checked ? row.draft_id : null)} />Restore this discarded draft for review.</label><button className="btn-primary mt-2" disabled={busy || confirmed !== row.draft_id} onClick={() => act(row, 'restore')}>Restore draft</button></div>}
        </li>)}</ul>
        {cursor && <button className="btn-secondary mt-4" disabled={busy} onClick={() => load(cursor)}>Load more drafts</button>}
      </>}
    </Card>
  </div>;
}
