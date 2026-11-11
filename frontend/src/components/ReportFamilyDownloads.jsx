import React, { useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";
import { ADMIN_ROLES } from "../lib/permissions";
import { isMinorAccount } from "../lib/billingAccess";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

const FAMILIES = new Set(["finance", "provider", "horse", "task", "inventory", "compliance"]);
const FORMATS = [["xlsx", "Excel"], ["pdf", "PDF"], ["manifest", "Manifest"]];

export default function ReportFamilyDownloads() {
  const { user } = useAuth();
  // Preserve the existing /reports audience; the server authorizes every source.
  if (!user || !ADMIN_ROLES.includes(user.role)) return null;
  return <DownloadWorkspace key={JSON.stringify([user.id, activeBarn?.get?.() || user.barn_id, user.role, user.minor_status])} />;
}

function DownloadWorkspace() {
  const [families, setFamilies] = useState(null);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(null);
  const [reload, setReload] = useState(0);
  const [status, setStatus] = useState("");
  const [category, setCategory] = useState("");
  const gate = useRef(false);
  const { user, capture, requestConfig, locked } = useOperationalContext(() => {
    setFamilies(null); setMessage(""); setError("");
  });
  useEffect(() => {
    let mounted = true;
    const context = capture();
    const current = () => mounted && context();
    setFamilies(null); setError(""); setMessage("");
    if (locked || !current()) return undefined;
    api.get("/reports/families", requestConfig).then(({ data }) => {
      if (!current()) return;
      if (!Array.isArray(data?.items)) throw new Error("Invalid report catalogue");
      setFamilies(data.items.filter((family) => FAMILIES.has(family.key)));
    }).catch(() => { if (current()) setError("Report downloads could not be loaded. Try again."); });
    return () => { mounted = false; };
  }, [capture, requestConfig, reload, locked]);

  const canDownload = (family) => family.readable === true && !(family.key === "finance" && isMinorAccount(user));
  const download = async (family, format) => {
    if (gate.current || locked || !canDownload(family) || !FAMILIES.has(family.key)) return;
    const current = capture();
    if (!current()) return;
    gate.current = true; setBusy(`${family.key}:${format}`); setError(""); setMessage("");
    try {
      const filters = { ...(status.trim() ? { status: status.trim() } : {}), ...(category.trim() ? { category: category.trim() } : {}) };
      const response = await api.post(`/reports/families/${family.key}/export`, { format, ...(Object.keys(filters).length ? { filters } : {}) },
        { ...requestConfig, ...(format === "manifest" ? {} : { responseType: "blob" }) });
      if (!current()) return;
      const content = format === "manifest" ? JSON.stringify(response.data, null, 2) : response.data;
      const type = format === "manifest" ? "application/json" : response.headers?.["content-type"] || "application/octet-stream";
      const url = URL.createObjectURL(new Blob([content], { type }));
      try {
        const link = document.createElement("a");
        link.href = url; link.download = `${family.key}-report.${format === "manifest" ? "json" : format}`;
        link.click();
      } finally { URL.revokeObjectURL(url); }
      const skipped = format === "manifest" ? response.data?.skipped_sources : response.headers?.["x-equinesync-skipped-sources"];
      const coverage = format === "manifest" ? response.data?.context?.coverage_state : response.headers?.["x-equinesync-coverage"];
      setMessage(`${family.label} download prepared.${coverage === "partial_due_to_source_cap" ? " This is a partial report, limited to 2,000 matching records per source. Use filters for a more specific selection." : " Review the file context for selection and coverage."}${skipped?.length ? " Sources you cannot access were omitted." : ""}`);
    } catch {
      if (current()) setError("The report could not be downloaded. Check your current access and try again.");
    } finally {
      if (current()) { gate.current = false; setBusy(null); }
    }
  };

  return <section className="mb-8 rounded-2xl border border-equine-hairline bg-white p-5" aria-labelledby="report-downloads-title">
    <h2 id="report-downloads-title" className="font-display text-3xl text-equine-ink">Report downloads</h2>
    <p className="mt-2 text-sm text-equine-inkMuted">Download records for the current facility. Each file includes only sources your account can read.</p>
    {locked ? <p role="status" className="mt-3">Report downloads are locked. Reopen after signing in.</p>
      : <>
        <p>Use a status or category to narrow the records in your file.</p>
        <label>Status <input value={status} maxLength={120} disabled={Boolean(busy)} onChange={(event) => setStatus(event.target.value)} /></label>
        <label>Category <input value={category} maxLength={120} disabled={Boolean(busy)} onChange={(event) => setCategory(event.target.value)} /></label>
        <button type="button" disabled={Boolean(busy)} onClick={() => { setStatus(""); setCategory(""); }}>Clear report filters</button>
        <button type="button" className="btn-secondary mt-3" disabled={Boolean(busy)} onClick={() => setReload((value) => value + 1)}>Refresh report downloads</button>
        {error && <p role="alert" className="mt-3">{error}</p>}
        {message && <p role="status" className="mt-3">{message}</p>}
        {!families && !error && <p role="status" className="mt-3">Loading report downloads…</p>}
        {families?.length === 0 && <p role="status" className="mt-3">No report families are available.</p>}
        <div className="mt-4 grid gap-4 md:grid-cols-2">
          {families?.map((family) => <div key={family.key} className="rounded-xl border border-equine-hairline p-4">
            <h3 className="font-semibold text-equine-ink">{family.label}</h3>
            {!canDownload(family) && <p className="mt-1 text-sm">No sources available to this account.</p>}
            <div className="mt-3 flex flex-wrap gap-2">
              {FORMATS.map(([format, label]) => <button key={format} type="button" className="btn-secondary text-sm"
                disabled={Boolean(busy) || !canDownload(family)} onClick={() => download(family, format)}
                aria-label={`Download ${family.label} ${label}`}>
                {busy === `${family.key}:${format}` ? "Preparing…" : label}
              </button>)}
            </div>
          </div>)}
        </div>
      </>}
  </section>;
}
