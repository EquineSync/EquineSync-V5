import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Card, PageHeader } from "../components/Primitives";
import { CsvImportPanel } from "../components/onboarding/RecordsStep";
import { api } from "../lib/api";

/**
 * Bulk import — every CSV kind in one place, for the records that have no
 * setup step of their own (medications, training logs, service providers)
 * and for re-importing after setup. The kinds and their columns come from
 * the API, so this page never disagrees with what the import accepts.
 */
const BulkImport = () => {
  const [kinds, setKinds] = useState([]);
  const [kind, setKind] = useState("");
  const [lastResult, setLastResult] = useState(null);

  useEffect(() => {
    api.get("/onboarding/csv-kinds")
      .then((r) => {
        const active = (r.data?.kinds || []).filter((k) => k.status === "active");
        setKinds(r.data?.kinds || []);
        if (active.length && !kind) setKind(active[0].kind);
      })
      .catch(() => setKinds([]));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const current = kinds.find((k) => k.kind === kind);
  const deferred = kinds.filter((k) => k.status === "deferred");

  return (
    <div data-testid="bulk-import-page">
      <PageHeader
        eyebrow="Records"
        title="Bulk import"
        subtitle="Load a spreadsheet of records. Every file is previewed row by row before anything is saved."
        action={<Link to="/settings" className="btn-secondary !py-1.5 !px-3 text-[12px]">Back to settings</Link>}
      />
      <Card>
        <label className="label-eyebrow block mb-2" htmlFor="bulk-import-kind">Record type</label>
        <select
          id="bulk-import-kind"
          data-testid="bulk-import-kind"
          value={kind}
          onChange={(e) => { setKind(e.target.value); setLastResult(null); }}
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
          <div className="mt-2 text-[12.5px] text-equine-sage" data-testid="bulk-import-result">
            Imported {lastResult.created}
            {lastResult.skipped ? ` · ${lastResult.skipped} skipped as duplicates` : ""}
            {lastResult.held ? ` · ${lastResult.held} held for guardian review` : ""}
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
