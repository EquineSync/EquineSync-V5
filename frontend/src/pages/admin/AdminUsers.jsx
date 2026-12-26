import { useSearchParams } from "react-router-dom";
/**
 * AdminUsers — paginated, searchable, filterable user roster with a
 * detail drawer. First Admin Portal MUTATION page (gated by platform
 * role, with confirmation modals for every sensitive action).
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, activeBarn, fmtDate } from "../../lib/api";
import { adminErrorText, adminReadError } from "../../lib/adminErrorText";
import { useAuth } from "../../context/AuthContext";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import UserStatusBadge from "./UserStatusBadge";
import AdminRowOpen from "./AdminRowOpen";
import AdminTableScroll from "./AdminTableScroll";
import UserDetailDrawer from "./UserDetailDrawer";
import ConfirmActionModal from "./ConfirmActionModal";

const ROLE_OPTIONS = ["", "horse_owner", "rider", "trainer", "barn_owner", "service_provider", "admin"];
const STATUS_OPTIONS = ["", "active", "pending_review", "rejected"];

const formatTs = (iso) => fmtDate(iso); // G1 A17: shared, date-only safe

export default function AdminUsers() {
  const {user}=useAuth();
  const [params]=useSearchParams();
  const key=JSON.stringify([user?.id,activeBarn?.get?.()||user?.barn_id||user?.primary_barn_id,user?.role,user?.platform_role,params.get("user"),params.get("action")]);
  return user?.id ? <AdminUsersBody key={key}/> : <p>Sign in to review platform users.</p>;
}

function AdminUsersBody() {
  const [params]=useSearchParams();
  const scope=useOperationalContext();
  const {user:actor,capture,requestConfig,locked}=scope;
  const generation=useRef(0);
  // A private-draft URL opens one review for its named target. Drawer refresh
  // and manual row selection must not replay that navigation intent.
  const queryActionConsumed=useRef(false);
  const [items, setItems] = useState(null);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);

  // Filters
  const [q, setQ] = useState("");
  const [role, setRole] = useState("");
  const [status, setStatus] = useState("");
  const [cursor, setCursor] = useState(0);
  const [nextCursor, setNextCursor] = useState(null);

  // Drawer + modal
  const [openUserId, setOpenUserId] = useState(params.get("user"));
  const [pendingAction, setPendingAction] = useState(null);     // {id, action, label, note?}
  const [busyAction, setBusyAction] = useState(null);

  const load = useCallback(async () => {
    if(locked)return;
    const current=capture(), attempt=++generation.current;
    setLoading(true); setErr(null);
    try {
      const params = new URLSearchParams();
      if (q) params.set("q", q);
      if (role) params.set("role", role);
      if (status) params.set("role_status", status);
      params.set("limit", "25");
      params.set("cursor", String(cursor));
      const { data } = await api.get(`/admin/portal/users?${params.toString()}`,requestConfig);
      if(!current()||attempt!==generation.current)return;
      setItems(data.items);
      setTotal(data.total);
      setNextCursor(data.next_cursor);
    } catch (e) {
      if(!current()||attempt!==generation.current)return;
      setErr(adminReadError(e, "Failed to load users."));
    } finally {
      if(current()&&attempt===generation.current)setLoading(false);
    }
  }, [q, role, status, cursor,capture,requestConfig,locked]);

  const invalidateLoad = useCallback(() => { generation.current++; }, []);
  useEffect(() => { load(); return invalidateLoad; }, [load, invalidateLoad]);

  const handleAction = (action) => {
    if (!openUserId) return;
    if(openUserId===params.get("user")&&action===params.get("action"))queryActionConsumed.current=true;
    const needsNote = action === "reject" || action === "request-info";
    if (needsNote) {
      setPendingAction({
        id: openUserId, action,
        label: action === "reject" ? "Reject user" : "Request more info",
        description: action === "reject"
          ? "Soft-rejects the user. They keep the account but lose access to gated features. This is reversible by a super_admin via direct DB change."
          : "Sets a note on the user's review; the account stays in pending_review.",
        noteLabel: "Reason / note",
        noteRequired: true,
        confirmLabel: action === "reject" ? "Reject" : "Send",
      });
    } else if (action === "suspend") {
      setPendingAction({
        id: openUserId, action,
        label: "Suspend user",
        description: "Suspended users lose login session access at the next request. Reversible via Reactivate.",
        confirmLabel: "Suspend",
      });
    } else if (action === "approve") {
      setPendingAction({
        id: openUserId, action,
        label: "Approve user",
        description: "Sets role_status to active. Optional barn assignment is not provided in this prompt — use the user record directly if needed.",
        confirmLabel: "Approve",
      });
    } else if (action === "reactivate") {
      setPendingAction({
        id: openUserId, action,
        label: "Reactivate user",
        description: "Clears the suspended state and restores access.",
        confirmLabel: "Reactivate",
      });
    }
  };

  const confirmMutation = async () => {
    if (!pendingAction) return;
    const current=capture();
    if(!current())return;
    setBusyAction(pendingAction.action);
    try {
      setPendingAction(null);
      // Refresh list and (optionally) refresh drawer by closing+reopening.
      const re = openUserId;
      setOpenUserId(null);
      await load();
      if(!current())return;
      setOpenUserId(re);
    } catch (e) {
      if(!current())return;
      setErr(adminErrorText(e, "Action failed."));
    } finally {
      if(current())setBusyAction(null);
    }
  };

  if(locked)return <p>Platform user details are locked. Reopen in your current context.</p>;
  return (
    <div className="max-w-6xl mx-auto" data-testid="admin-users-page">
      <div className="mb-6">
        <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70 font-medium">
          Admin Portal · Users
        </div>
        <h1 className="font-display text-3xl font-medium text-equinesync-graphite mt-2">User management</h1>
        <p className="mt-2 text-[14px] text-equinesync-graphite/70 max-w-2xl">
          Search and review platform users. Sensitive actions are gated by
          your platform role and require confirmation.
        </p>
      </div>

      {/* Filter bar */}
      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 p-4 mb-4 flex flex-wrap items-end gap-3"
           data-testid="admin-users-filters">
        <div className="flex-1 min-w-[220px]">
          <label className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1">Search</label>
          <input
            type="text"
            value={q}
            onChange={(e) => { generation.current++;setCursor(0); setQ(e.target.value); }}
            placeholder="Email or full name"
            data-testid="admin-users-search"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equinesync-frost text-[14px] focus:outline-none focus:border-equinesync-slate"
          />
        </div>
        <div className="min-w-[160px]">
          <label className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1">Role</label>
          <select
            value={role}
            onChange={(e) => { generation.current++;setCursor(0); setRole(e.target.value); }}
            data-testid="admin-users-role-filter"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px]"
          >
            {ROLE_OPTIONS.map((o) => (<option key={o} value={o}>{o || "Any role"}</option>))}
          </select>
        </div>
        <div className="min-w-[160px]">
          <label className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1">Status</label>
          <select
            value={status}
            onChange={(e) => { generation.current++;setCursor(0); setStatus(e.target.value); }}
            data-testid="admin-users-status-filter"
            className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px]"
          >
            {STATUS_OPTIONS.map((o) => (<option key={o} value={o}>{o ? o.replace(/_/g, " ") : "Any status"}</option>))}
          </select>
        </div>
        <div className="text-[14px] text-equinesync-graphite/70 ml-auto">
          {total.toLocaleString()} total
        </div>
      </div>

      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80"
             data-testid="admin-users-error">
          {err}
        </div>
      )}

      {/* Table */}
      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 overflow-hidden">
        {loading && !items && (
          <div className="p-6 space-y-3" data-testid="admin-users-loading">
            {[0,1,2,3,4].map((i) => (
              <div key={i} className="h-9 bg-equinesync-graphite/5 rounded animate-pulse" />
            ))}
          </div>
        )}
        {!loading && items && items.length === 0 && (
          <div className="p-10 text-center text-[14px] text-equinesync-graphite/70" data-testid="admin-users-empty">
            No users match the current filters.
          </div>
        )}
        {items && items.length > 0 && (
          <AdminTableScroll label="Users table">
          <table className="w-full text-[14px]" data-testid="admin-users-table">
            <thead className="bg-equinesync-frost border-b border-equinesync-graphite/10">
              <tr className="text-left text-[14px] tracking-[0.18em] uppercase text-equinesync-graphite/70">
                <th className="px-4 py-3 font-medium">Email</th>
                <th className="px-4 py-3 font-medium">Role</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium hidden md:table-cell">Platform</th>
                <th className="px-4 py-3 font-medium hidden md:table-cell">Created</th>
              </tr>
            </thead>
            <tbody>
              {items.map((u) => (
                <tr
                  key={u.id}
                  data-testid={`admin-users-row-${u.id}`}
                  onClick={() => setOpenUserId(u.id)}
                  className="border-b border-equinesync-graphite/5 last:border-b-0 hover:bg-equinesync-frost cursor-pointer"
                >
                  <td className="px-4 py-3">
                    <AdminRowOpen record={u.id} onOpen={() => setOpenUserId(u.id)}>
                      <span className="block text-equinesync-graphite font-medium">{u.full_name || "—"}</span>{" "}
                      <span className="block text-equinesync-graphite/70 text-[14px]">{u.email}</span>
                    </AdminRowOpen>
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/75">{u.role || "—"}</td>
                  <td className="px-4 py-3">
                    <div className="flex flex-wrap gap-1">
                      <UserStatusBadge value={u.role_status} />
                      {u.account_status === "suspended" && (
                        <UserStatusBadge value="suspended" kind="account" />
                      )}
                    </div>
                  </td>
                  <td className="px-4 py-3 hidden md:table-cell">
                    {u.platform_role ? <UserStatusBadge value={u.platform_role} kind="platform" /> : (
                      <span className="text-equinesync-graphite/70">—</span>
                    )}
                  </td>
                  <td className="px-4 py-3 text-equinesync-graphite/70 hidden md:table-cell">
                    {formatTs(u.created_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </AdminTableScroll>
        )}

        {/* Pagination */}
        {items && items.length > 0 && (
          <div className="px-4 py-3 border-t border-equinesync-graphite/10 flex justify-between items-center text-[14px] text-equinesync-graphite/70"
               data-testid="admin-users-pagination">
            <div>
              Showing {cursor + 1}–{cursor + items.length} of {total.toLocaleString()}
            </div>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={cursor === 0}
                onClick={() => setCursor(Math.max(0, cursor - 25))}
                data-testid="admin-users-prev"
                className="px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 disabled:opacity-40"
              >
                Previous
              </button>
              <button
                type="button"
                disabled={nextCursor === null}
                onClick={() => setCursor(nextCursor)}
                data-testid="admin-users-next"
                className="px-3 py-1.5 rounded-lg border border-equinesync-graphite/15 disabled:opacity-40"
              >
                Next
              </button>
            </div>
          </div>
        )}
      </div>

      <UserDetailDrawer
        key={openUserId||"closed"}
        userId={openUserId}
        actor={actor}
        open={!!openUserId}
        onClose={() => setOpenUserId(null)}
        onAction={handleAction}
        busyAction={busyAction}
        initialAction={openUserId===params.get("user")&&!queryActionConsumed.current?params.get("action"):null}
      />

      <ConfirmActionModal
        subjectId={pendingAction?.id}
        action={pendingAction?.action}
        open={!!pendingAction}
        title={pendingAction?.label || ""}
        description={pendingAction?.description}
        confirmLabel={pendingAction?.confirmLabel || "Confirm"}
        noteLabel={pendingAction?.noteLabel}
        noteRequired={pendingAction?.noteRequired}
        busy={!!busyAction}
        onCancel={() => setPendingAction(null)}
        onConfirm={confirmMutation}
        testId={`admin-confirm-${pendingAction?.action || "none"}`}
      />
    </div>
  );
}
