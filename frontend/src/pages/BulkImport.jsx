import React, { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { Card, PageHeader } from "../components/Primitives";
import { CsvImportPanel } from "../components/onboarding/RecordsStep";
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { requestRecoveryLeave } from "../lib/recoveryLifecycle";
import useSetupPageScope from "../hooks/useSetupPageScope";

/**
 * Bulk import — every CSV kind in one place, for the records that have no
 * setup step of their own (medications, training logs, service providers)
 * and for re-importing after setup. The kinds and their columns come from
 * the API, so this page never disagrees with what the import accepts.
 */
const BulkImport = () => {
  const { user } = useAuth();
  const barn = activeBarn.get() || user?.barn_id || user?.primary_barn_id;
  return <ImportWorkspace key={JSON.stringify([user?.id, barn, user?.role])} user={user} barn={barn} />;
};
function ImportWorkspace({ user, barn }) {
  const location = useLocation();
  const requestedKind = useRef(new URLSearchParams(location.search).get("kind"));
  const [kinds, setKinds] = useState([]);
  const [kind, setKind] = useState("");
  const [lastResult, setLastResult] = useState(null);

  const [loadError, setLoadError] = useState(false);
  const [switchError, setSwitchError] = useState("");
  const [retry, setRetry] = useState(0);
  const [switching, setSwitching] = useState(false);
  const switchGate = useRef(false);
  const scope = useSetupPageScope(user, barn, () => { setKinds([]); setKind(""); setLastResult(null); setLoadError(false); setSwitchError(""); });
  const { config, capture, current: isCurrent } = scope;
  useEffect(() => {
    const attempt = capture(); let live = true;
    setLoadError(false);
    api.get("/onboarding/csv-kinds", config).then((r) => {
      if (!live || !isCurrent(attempt)) return;
      const active = (r.data?.kinds || []).filter((k) => k.status === "active");
      setKinds(r.data?.kinds || []);
      setKind(active.some((k) => k.kind === requestedKind.current) ? requestedKind.current : active[0]?.kind || "");
    }).catch(() => { if (live && isCurrent(attempt)) setLoadError(true); });
    return () => { live = false; };
  }, [config, capture, isCurrent, retry]);
  const chooseKind = async (next) => {
    if (switchGate.current || scope.locked || !kinds.some((k) => k.kind === next && k.status === "active")) return;
    switchGate.current = true; setSwitching(true); setSwitchError("");
    const attempt = capture();
    try { await requestRecoveryLeave(() => {
      if (!isCurrent(attempt)) return false;
      setKind(next); setLastResult(null); return true;
    }); } catch { if (isCurrent(attempt)) setSwitchError("The current input could not be preserved. Stay on this record type and check its recovery status."); } finally { if (isCurrent(attempt)) { switchGate.current = false; setSwitching(false); } }
  };
  if (scope.locked) return <p role="status">Import is locked. Reopen this page after signing in again.</p>;

  const current = kinds.find((k) => k.kind === kind);
  const deferred = kinds.filter((k) => k.status === "deferred");

  return (
    <div data-testid="bulk-import-page">
      <PageHeader
        eyebrow="Records"
        title="Bulk import"
        subtitle="Load a spreadsheet of records. Private recovery preserves your CSV input; review the preview before importing official records."
        action={<Link to="/settings" className="btn-secondary !py-1.5 !px-3 text-[12px]">Back to settings</Link>}
      />
      {switchError && <p role="alert">{switchError}</p>}
      {loadError && <p role="alert">Import types could not be loaded.<button className="btn-secondary ml-3" onClick={() => setRetry((n) => n + 1)}>Retry import types</button></p>}
      <Card>
        <label className="label-eyebrow block mb-2" htmlFor="bulk-import-kind">Record type</label>
        <select
          id="bulk-import-kind"
          data-testid="bulk-import-kind"
          value={kind}
          disabled={switching}
          onChange={(e) => chooseKind(e.target.value)}
          className="w-full md:w-80 bg-equine-card border border-equine-graphite/60 rounded-lg px-3 py-2 text-[13px] text-equine-silver focus:border-equine-lilac outline-none"
        >
          {kinds.filter((k) => k.status === "active").map((k) => (
            <option key={k.kind} value={k.kind}>{k.label}</option>
          ))}
        </select>
        {current && (
          <div className="mt-3 text-[12.5px] text-equine-platinum/70" data-testid="bulk-import-columns">
            <span className="text-equine-silver">Columns:</span> {current.columns.join(", ")}
            {current.note && <div className="mt-1 text-equine-platinum/60">{current.note}</div>}
            {current.setup_role_required && <div className="mt-1 text-equine-platinum/60">Requires an owner, manager or admin account.</div>}
          </div>
        )}
        <div className="mt-4">
          {kind && (
            <CsvImportPanel
              key={kind}
              kind={kind}
              label={current?.label?.toLowerCase()}
              defaultOpen
              onImported={(result) => setLastResult(result)}
            />
          )}
        </div>
        {lastResult && (
          <div className={`mt-2 text-[12.5px] ${lastResult.errors || lastResult.held ? "text-equine-amber" : "text-equine-sage"}`} data-testid="bulk-import-result">
            {lastResult.errors || lastResult.held ? "Partial import · " : ""}Imported {lastResult.created}
            {lastResult.skipped ? ` · ${lastResult.skipped} skipped as duplicates` : ""}
            {lastResult.held ? ` · ${lastResult.held} held for guardian review` : ""}
            {lastResult.errors ? ` · ${lastResult.errors} unresolved errors; review the retained CSV input` : ""}
          </div>
        )}
      </Card>
      {deferred.length > 0 && (
        <Card className="mt-6" hover={false}>
          <div className="label-eyebrow mb-2">Not imported in bulk</div>
          {deferred.map((k) => (
            <div key={k.kind} className="text-[12.5px] text-equine-platinum/70">
              <span className="text-equine-silver">{k.label}.</span> {k.note}
            </div>
          ))}
        </Card>
      )}
    </div>
  );
};

export default BulkImport;
