// FD-2026-09-20-28 PA-04: who holds an EquineSync platform role. Readable by
// super_admin only, so the founder can attest the list (before the pilot,
// before hard launch, each quarter end) without a database query. Nothing
// here sets a role: the only assignment path is scripts/bootstrap_platform_admin.py.
import React, { useEffect, useState } from "react";
import { api } from "../../lib/api";
import AdminTableScroll from "./AdminTableScroll";

export default function AdminPlatformRoles() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    api.get("/admin/portal/platform-roles")
      .then((r) => setData(r.data))
      .catch((e) => setError(e?.response?.status === 403 ? "Your platform role does not have access to this list." : "Could not load the list."));
  }, []);

  return (
    <div className="max-w-6xl mx-auto" data-testid="admin-platform-roles-page">
      <div className="mb-6">
        <div className="text-[11px] tracking-[0.28em] uppercase text-equinesync-graphite/55 font-medium"><span className="normal-case">EquineSync</span> Admin · Platform roles</div>
        <h1 className="font-display text-3xl font-medium text-equinesync-graphite mt-2">Platform role holders</h1>
        <p className="mt-2 text-[13.5px] text-equinesync-graphite/65 max-w-2xl">
          Every account carrying a platform role. These are EquineSync personnel only, never a client. Roles are
          assigned and removed only by the Founder through the bootstrap script, which writes an audit entry; no page
          or route can change them. Attest this list before the pilot, before hard launch, and at each quarter end.
        </p>
      </div>
      {error && <div role="alert" data-testid="admin-platform-roles-error" className="text-[13px] font-medium text-equinesync-graphite">{error}</div>}
      {data && (
        <>
          <div className="text-[12.5px] text-equinesync-graphite/60 mb-3" data-testid="admin-platform-roles-count">
            {data.count} holder{data.count === 1 ? "" : "s"} · assignment path {data.assignment_path}
          </div>
          <div className="overflow-hidden rounded-xl border border-equinesync-graphite/15">
            <AdminTableScroll label="Platform roles table">
              <table className="w-full text-[13px]">
                <thead className="text-left text-[11px] uppercase tracking-[0.16em] text-equinesync-graphite/55">
                  <tr><th className="px-3 py-2">Email</th><th className="px-3 py-2">Name</th><th className="px-3 py-2">Platform role</th><th className="px-3 py-2">Set at</th><th className="px-3 py-2">Set by</th></tr>
                </thead>
                <tbody>
                  {data.items.map((row) => (
                    <tr key={row.user_id} data-testid={`platform-role-${row.user_id}`} className="border-t border-equinesync-graphite/10">
                      <td className="px-3 py-2">{row.email}</td>
                      <td className="px-3 py-2">{row.full_name || "—"}</td>
                      <td className="px-3 py-2 font-medium">{row.platform_role}</td>
                      <td className="px-3 py-2">{row.set_at || "—"}</td>
                      <td className="px-3 py-2">{row.set_by}</td>
                    </tr>
                  ))}
                  {data.items.length === 0 && (
                    <tr><td colSpan={5} className="px-3 py-6 text-center text-equinesync-graphite/55">No platform roles are set.</td></tr>
                  )}
                </tbody>
              </table>
            </AdminTableScroll>
          </div>
        </>
      )}
    </div>
  );
}
