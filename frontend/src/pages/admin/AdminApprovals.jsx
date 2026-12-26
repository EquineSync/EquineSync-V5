/**
 * AdminApprovals — pending-review queue.
 *
 * Reuses UserDetailDrawer + ConfirmActionModal from AdminUsers so the
 * approve / reject / request-info flows behave identically. The page
 * only renders users with role_status="pending_review".
 */
import React, { useCallback, useEffect, useState } from "react";
import { api, fmtDate } from "../../lib/api";
import { adminErrorText, adminReadError } from "../../lib/adminErrorText";
import { useAuth } from "../../context/AuthContext";
import UserStatusBadge from "./UserStatusBadge";
import AdminRowOpen from "./AdminRowOpen";
import AdminTableScroll from "./AdminTableScroll";
import UserDetailDrawer from "./UserDetailDrawer";
import ConfirmActionModal from "./ConfirmActionModal";

const formatTs = (iso) => fmtDate(iso); // G1 A17: shared, date-only safe

export default function AdminApprovals() {
  const { user: actor } = useAuth();
  const [items, setItems] = useState(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);

  const [openUserId, setOpenUserId] = useState(null);
  const [pendingAction, setPendingAction] = useState(null);
  const [busyAction, setBusyAction] = useState(null);

  const load = useCallback(async () => {
    setLoading(true); setErr(null);
    try {
      const { data } = await api.get("/admin/portal/approvals?limit=100");
      setItems(data.items);
    } catch (e) {
      setErr(adminReadError(e, "Failed to load approvals."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const handleAction = (action) => {
    if (!openUserId) return;
    if (action === "approve") {
      setPendingAction({
        id: openUserId, action,
        label: "Approve user",
        description: "Sets role_status to active.",
        confirmLabel: "Approve",
      });
    } else if (action === "reject") {
      setPendingAction({
        id: openUserId, action,
        label: "Reject user",
        description: "Soft-reject the application. The account stays for audit history.",
        noteLabel: "Reason / note",
        noteRequired: true,
        confirmLabel: "Reject",
      });
    } else if (action === "request-info") {
      setPendingAction({
        id: openUserId, action,
        label: "Request more info",
        description: "Sets an info-requested timestamp + note on the user. Status stays pending_review.",
        noteLabel: "What do you need from them?",
        noteRequired: true,
        confirmLabel: "Send",
      });
    }
  };

  const confirmMutation = async () => {
    if (!pendingAction) return;
    setBusyAction(pendingAction.action);
    try {
      setPendingAction(null);
      setOpenUserId(null);
      await load();
    } catch (e) {
      setErr(adminErrorText(e, "Action failed."));
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <div className="max-w-6xl mx-auto" data-testid="admin-approvals-page">
      <div className="mb-6">
        <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70 font-medium">
          Admin Portal · Approvals
        </div>
        <h1 className="font-display text-3xl font-medium text-equinesync-graphite mt-2">Pending approvals</h1>
        <p className="mt-2 text-[14px] text-equinesync-graphite/70 max-w-2xl">
          Marketplace signups waiting for platform-admin review. All
          decisions are audit-logged with the actor, target, before/after
          status, and whether a reviewer note was provided.
        </p>
      </div>

      {err && (
        <div className="mb-4 rounded-lg border border-equinesync-graphite/15 bg-equine-surface p-4 text-[14px] text-equinesync-graphite/80"
             data-testid="admin-approvals-error">
          {err}
        </div>
      )}

      <div className="bg-equine-surface rounded-xl border border-equinesync-graphite/10 overflow-hidden">
        {loading && !items && (
          <div className="p-6 space-y-3" data-testid="admin-approvals-loading">
            {[0,1,2,3].map((i) => <div key={i} className="h-9 bg-equinesync-graphite/5 rounded animate-pulse" />)}
          </div>
        )}
        {!loading && items && items.length === 0 && (
          <div className="p-10 text-center text-[14px] text-equinesync-graphite/70" data-testid="admin-approvals-empty">
            Inbox zero — no users currently awaiting review.
          </div>
        )}
        {items && items.length > 0 && (
          <AdminTableScroll label="Approvals table">
          <table className="w-full text-[14px]" data-testid="admin-approvals-table">
            <thead className="bg-equinesync-frost border-b border-equinesync-graphite/10">
              <tr className="text-left text-[14px] tracking-[0.18em] uppercase text-equinesync-graphite/70">
                <th className="px-4 py-3 font-medium">Applicant</th>
                <th className="px-4 py-3 font-medium">Role</th>
                <th className="px-4 py-3 font-medium hidden md:table-cell">Signed up</th>
                <th className="px-4 py-3 font-medium">Status</th>
              </tr>
            </thead>
            <tbody>
              {items.map((u) => (
                <tr
                  key={u.id}
                  data-testid={`admin-approvals-row-${u.id}`}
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
                  <td className="px-4 py-3 text-equinesync-graphite/70 hidden md:table-cell">
                    {formatTs(u.created_at)}
                  </td>
                  <td className="px-4 py-3">
                    <UserStatusBadge value={u.role_status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </AdminTableScroll>
        )}
      </div>

      <UserDetailDrawer
        userId={openUserId}
        actor={actor}
        open={!!openUserId}
        onClose={() => setOpenUserId(null)}
        onAction={handleAction}
        busyAction={busyAction}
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
