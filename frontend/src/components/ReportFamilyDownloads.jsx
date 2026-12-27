import React, { useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";
import { ADMIN_ROLES } from "../lib/permissions";
import { isMinorAccount } from "../lib/billingAccess";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { FamilySettings, PreviewResult, SavedSettings, applicableHere, choiceFromDefinition, emptyChoice, incompleteReason,
  settingsBody } from "./ReportFamilySettings";

const FAMILIES = new Set(["finance", "provider", "horse", "task", "inventory", "compliance"]);
const FORMATS = [["xlsx", "Excel"], ["pdf", "PDF"], ["manifest", "Manifest"]];

// Blob.text() where the browser has it, else FileReader (older engines and the test DOM).
function blobText(blob) {
  if (typeof blob.text === "function") return blob.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob);
  });
}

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
  // FF-37-R002: present only when the catalogue carries a settings block (COMMS_FEATURES=report_settings).
  const [settings, setSettings] = useState(null);
  const [choices, setChoices] = useState({});
  const [previews, setPreviews] = useState({});
  const [saved, setSaved] = useState(null);
  // Save, use and delete wait for the saved-settings list, so a late list can never replace a newer change.
  const [listSettled, setListSettled] = useState(false);
  const gate = useRef(false);
  const { user, capture, requestConfig, locked } = useOperationalContext(() => {
    setFamilies(null); setMessage(""); setError(""); setSettings(null); setChoices({}); setPreviews({}); setSaved(null);
    setListSettled(false);
  });
  useEffect(() => {
    let mounted = true;
    const context = capture();
    const current = () => mounted && context();
    setFamilies(null); setError(""); setMessage(""); setSettings(null); setPreviews({}); setSaved(null); setListSettled(false);
    if (locked || !current()) return undefined;
    api.get("/reports/families", requestConfig).then(({ data }) => {
      if (!current()) return;
      if (!Array.isArray(data?.items)) throw new Error("Invalid report catalogue");
      setFamilies(data.items.filter((family) => FAMILIES.has(family.key)));
      const meta = data.settings && typeof data.settings === "object" ? data.settings : null;
      setSettings(meta);
      if (meta) {
        api.get("/reports/settings", requestConfig).then(({ data: list }) => {
          if (!current()) return;
          if (!Array.isArray(list?.items)) throw new Error("Invalid settings list");
          setSaved(list.items); setListSettled(true);
        }).catch(() => { if (current()) { setSaved(null); setListSettled(true); setError("Saved report settings could not be loaded. Refresh Report Downloads."); } });
      }
    }).catch(() => { if (current()) setError("Report downloads could not be loaded. Try again."); });
    return () => { mounted = false; };
  }, [capture, requestConfig, reload, locked]);

  const canDownload = (family) => family.readable === true && !(family.key === "finance" && isMinorAccount(user));
  const filterBody = () => {
    const filters = { ...(status.trim() ? { status: status.trim() } : {}), ...(category.trim() ? { category: category.trim() } : {}) };
    return Object.keys(filters).length ? { filters } : {};
  };
  const choiceFor = (family) => choices[family.key] || emptyChoice();
  const extraFor = (family) => (settings ? settingsBody(choiceFor(family), family) : {});
  // Server words where it gives them (a refused choice says why); otherwise a plain sentence. On these routes a
  // bare 404 means the settings were switched off since the page loaded. A file download's refusal arrives as a
  // Blob, so its JSON is read first.
  const refusal = async (err, fallback, { offOn404 = true } = {}) => {
    let detail = err?.response?.data?.detail;
    const data = err?.response?.data;
    if (detail === undefined && typeof Blob !== "undefined" && data instanceof Blob) {
      try { detail = JSON.parse(await blobText(data))?.detail; } catch { detail = undefined; }
    }
    if (err?.response?.status === 404 && offOn404 && (detail === undefined || detail === "Not found")) {
      return "Report settings are not available right now. Refresh Report Downloads.";
    }
    return typeof detail === "string" && detail.length <= 200 ? detail : fallback;
  };
  const run = async (key, work, fallback, options) => {
    if (gate.current || locked) return;
    const current = capture();
    if (!current()) return;
    gate.current = true; setBusy(key); setError(""); setMessage("");
    try { await work(current); } catch (err) {
      const text = await refusal(err, fallback, options);
      if (current()) setError(text);
    } finally { if (current()) { gate.current = false; setBusy(null); } }
  };
  // A preview describes one selection: any change to the shared filters makes every preview stale.
  const clearPreviews = () => setPreviews({});
  const preview = (family) => run(`${family.key}:preview`, async (current) => {
    const { data } = await api.post(`/reports/families/${family.key}/preview`, { format: "xlsx", ...filterBody(), ...extraFor(family) }, requestConfig);
    if (current()) setPreviews((all) => ({ ...all, [family.key]: data }));
  }, "The preview could not be prepared. Check your current access and try again.");
  const saveSetting = (family, name, done) => listSettled && run(`${family.key}:save`, async (current) => {
    const { data } = await api.post("/reports/settings", { name, family: family.key, ...filterBody(), ...extraFor(family) }, requestConfig);
    if (!current()) return;
    setSaved((items) => [...(items || []).filter((item) => item.id !== data?.id), data].sort((a, b) => String(a.name).localeCompare(String(b.name))));
    setMessage(`Saved "${data?.name || name}" to your report settings.`); done();
  }, "The setting could not be saved. Try again.");
  const applySetting = (item) => {
    const definition = item?.definition || {};
    if (!FAMILIES.has(definition.family) || !applicableHere(definition)) return;
    setChoices((all) => ({ ...all, [definition.family]: choiceFromDefinition(definition) }));
    const filters = definition.filters || {};
    setStatus(typeof filters.status === "string" ? filters.status : ""); setCategory(typeof filters.category === "string" ? filters.category : "");
    clearPreviews();
    setMessage(`Using "${item.name}". Preview or download to run it with your access now.`); setError("");
  };
  const deleteSetting = (item) => run(`delete:${item.id}`, async (current) => {
    try {
      await api.delete(`/reports/settings/${encodeURIComponent(item.id)}`, requestConfig);
    } catch (err) {
      // Already gone (another tab deleted it): the list catches up and says so.
      if (err?.response?.status === 404 && err?.response?.data?.detail === "Report setting not found.") {
        if (current()) { setSaved((items) => (items || []).filter((entry) => entry.id !== item.id)); setMessage(`"${item.name}" was already deleted.`); }
        return;
      }
      throw err;
    }
    if (!current()) return;
    setSaved((items) => (items || []).filter((entry) => entry.id !== item.id));
    setMessage(`Deleted "${item.name}".`);
  }, "The setting could not be deleted. Try again.");
  const download = async (family, format) => {
    if (gate.current || locked || !canDownload(family) || !FAMILIES.has(family.key)) return;
    if (settings && incompleteReason(choiceFor(family), family)) return;
    const current = capture();
    if (!current()) return;
    gate.current = true; setBusy(`${family.key}:${format}`); setError(""); setMessage("");
    try {
      const response = await api.post(`/reports/families/${family.key}/export`, { format, ...filterBody(), ...extraFor(family) },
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
    } catch (err) {
      const fallback = "The report could not be downloaded. Check your current access and try again.";
      const text = settings ? await refusal(err, fallback) : fallback;
      if (current()) setError(text);
    } finally {
      if (current()) { gate.current = false; setBusy(null); }
    }
  };

  return <section className="mb-8 rounded-2xl border border-equine-hairline bg-equine-surface p-5" aria-labelledby="report-downloads-title">
    <h2 id="report-downloads-title" className="font-display text-3xl text-equine-ink">Report Downloads</h2>
    <p className="mt-2 text-sm text-equine-inkMuted">Download records for the current facility. Each file includes only sources your account can read.</p>
    {locked ? <p role="status" className="mt-3">Report downloads are locked. Reopen after signing in.</p>
      : <>
        <p>Use a status or category to narrow the records in your file.</p>
        <label>Status <input value={status} maxLength={120} disabled={Boolean(busy)} onChange={(event) => { setStatus(event.target.value); clearPreviews(); }} /></label>
        <label>Category <input value={category} maxLength={120} disabled={Boolean(busy)} onChange={(event) => { setCategory(event.target.value); clearPreviews(); }} /></label>
        <button type="button" disabled={Boolean(busy)} onClick={() => { setStatus(""); setCategory(""); clearPreviews(); }}>Clear Report Filters</button>
        <button type="button" className="btn-secondary mt-3" disabled={Boolean(busy)} onClick={() => setReload((value) => value + 1)}>Refresh Report Downloads</button>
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
                disabled={Boolean(busy) || !canDownload(family) || Boolean(settings && incompleteReason(choiceFor(family), family))}
                onClick={() => download(family, format)}
                aria-label={`Download ${family.label} ${label}`}>
                {busy === `${family.key}:${format}` ? "Preparing…" : label}
              </button>)}
            </div>
            {settings && canDownload(family) && <FamilySettings family={family} choice={choiceFor(family)}
              onChange={(choice) => { setChoices((all) => ({ ...all, [family.key]: choice })); setPreviews((all) => ({ ...all, [family.key]: undefined })); }}
              disabled={Boolean(busy)} defaultGroupBy={settings.default_group_by} saveBlocked={!listSettled}
              onPreview={() => preview(family)} onSave={(name, done) => saveSetting(family, name, done)} />}
            {settings && previews[family.key] && <PreviewResult preview={previews[family.key]} />}
          </div>)}
        </div>
        {settings && saved && families && <SavedSettings items={saved} families={families} disabled={Boolean(busy) || !listSettled}
          onUse={applySetting} onDelete={deleteSetting} />}
      </>}
  </section>;
}
