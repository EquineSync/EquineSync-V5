import React from "react";

// FF-37-R002 / R014: report periods, views, columns and named settings, shown only when GET /reports/families
// carries a `settings` block (COMMS_FEATURES=report_settings). The server checks every choice again on each run.

export const PERIODS = [["all", "All dates"], ["this_month", "This month"], ["last_30_days", "Last 30 days"],
  ["custom", "Custom dates"]];
export const VIEWS = [["detail", "Detail"], ["summary", "Summary"]];

export const emptyChoice = () => ({ view: "detail", period: "all", start: "", end: "", groupBy: "", columns: {} });

// A saved definition (core/report_settings.stored_definition) back into the controls.
export function choiceFromDefinition(definition) {
  const period = definition?.period || {};
  return {
    view: definition?.view === "summary" ? "summary" : "detail",
    period: PERIODS.some(([kind]) => kind === period.kind) ? period.kind : "all",
    start: period.kind === "custom" ? period.start || "" : "",
    end: period.kind === "custom" ? period.end || "" : "",
    groupBy: definition?.group_by || "",
    columns: definition?.columns && typeof definition.columns === "object" ? definition.columns : {},
  };
}

// Only what differs from the defaults is sent, so a download with nothing chosen is the request it always was.
export function settingsBody(choice, family) {
  const body = {};
  if (choice.view === "summary") body.view = "summary";
  if (choice.period === "custom") body.period = { kind: "custom", start: choice.start, end: choice.end };
  else if (choice.period !== "all") body.period = { kind: choice.period };
  const columns = {};
  for (const source of family.sources || []) {
    const chosen = choice.columns[source.key];
    const permitted = source.permitted_columns || [];
    // Omitted only when it is exactly the permitted set, member for member; anything else is sent for the server
    // to check (a catalogue that changed since the choice was made is refused there, not quietly widened here).
    const same = Array.isArray(chosen) && chosen.length === permitted.length && permitted.every((c) => chosen.includes(c));
    if (Array.isArray(chosen) && !same) columns[source.key] = chosen;
  }
  if (Object.keys(columns).length) body.columns = columns;
  if (choice.view === "summary" && choice.groupBy) body.group_by = choice.groupBy;
  return body;
}

// A choice the server would refuse before anything is read: a custom period without both dates, or a source with
// every column unticked. Downloads, preview and save wait until it is whole.
export function incompleteReason(choice, family) {
  if (choice.period === "custom" && (!choice.start || !choice.end)) return "Choose both dates for a custom period.";
  const empty = (family.sources || []).find((source) => Array.isArray(choice.columns[source.key]) && choice.columns[source.key].length === 0);
  return empty ? `Keep at least one ${empty.label} column.` : "";
}

// The screen has a field for one status and one category. A saved setting holding anything else (a type, or more
// than one value) is not applied here: dropping a filter would run it wider than it was saved.
export const SCREEN_FILTERS = ["status", "category"];
export function applicableHere(definition) {
  const filters = definition?.filters || {};
  return Object.entries(filters).every(([key, value]) => SCREEN_FILTERS.includes(key) && typeof value === "string");
}

export const groupableColumns = (family) => [...new Set((family.sources || [])
  .filter((source) => source.readable).flatMap((source) => source.permitted_columns || []))];

export function FamilySettings({ family, choice, onChange, disabled, onPreview, onSave, defaultGroupBy, saveBlocked = false }) {
  const [name, setName] = React.useState("");
  const set = (patch) => onChange({ ...choice, ...patch });
  const id = (part) => `report-${family.key}-${part}`;
  const incomplete = incompleteReason(choice, family);
  const groupable = groupableColumns(family);
  const readable = (family.sources || []).filter((source) => source.readable);
  const toggleColumn = (source, column) => {
    const current = choice.columns[source.key] || source.permitted_columns || [];
    const next = current.includes(column) ? current.filter((c) => c !== column) : [...current, column];
    set({ columns: { ...choice.columns, [source.key]: (source.permitted_columns || []).filter((c) => next.includes(c)) } });
  };
  return <details className="mt-3 rounded-lg border border-equine-hairline p-3">
    <summary className="cursor-pointer text-sm font-semibold text-equine-ink">Report settings</summary>
    <fieldset className="mt-2" disabled={disabled}>
      <legend className="text-sm text-equine-ink">View</legend>
      {VIEWS.map(([value, label]) => <label key={value} className="mr-4 text-sm">
        <input type="radio" name={id("view")} value={value} checked={choice.view === value}
          onChange={() => set({ view: value })} /> {label}
      </label>)}
      <p className="text-xs text-equine-inkMuted">Detail lists each record. Summary groups records by one column.</p>
    </fieldset>
    {choice.view === "summary" && <label className="mt-2 block text-sm">Group by{" "}
      <select value={choice.groupBy} disabled={disabled} onChange={(event) => set({ groupBy: event.target.value })}>
        <option value="">{defaultGroupBy ? `Default (${defaultGroupBy})` : "Default"}</option>
        {groupable.map((column) => <option key={column} value={column}>{column}</option>)}
        {choice.groupBy && !groupable.includes(choice.groupBy) && <option value={choice.groupBy}>{choice.groupBy} (saved)</option>}
      </select>
    </label>}
    <label className="mt-2 block text-sm">Period{" "}
      <select value={choice.period} disabled={disabled} onChange={(event) => set({ period: event.target.value })}>
        {PERIODS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
    </label>
    {choice.period === "custom" && <div className="mt-2 flex flex-wrap gap-3 text-sm">
      <label>From <input type="date" value={choice.start} disabled={disabled}
        onChange={(event) => set({ start: event.target.value })} /></label>
      <label>To <input type="date" value={choice.end} disabled={disabled}
        onChange={(event) => set({ end: event.target.value })} /></label>
    </div>}
    <p className="mt-1 text-xs text-equine-inkMuted">Dates are read in this facility's time zone. The preview shows which.
      {undatedNote(family)}</p>
    {readable.map((source) => (source.permitted_columns || []).length > 0 && <fieldset key={source.key} className="mt-2" disabled={disabled}>
      <legend className="text-sm text-equine-ink">{source.label} columns</legend>
      <div className="flex flex-wrap gap-x-4">
        {source.permitted_columns.map((column) => <label key={column} className="text-xs">
          <input type="checkbox" checked={(choice.columns[source.key] || source.permitted_columns).includes(column)}
            onChange={() => toggleColumn(source, column)} /> {column}
        </label>)}
      </div>
    </fieldset>)}
    <div className="mt-3 flex flex-wrap items-end gap-2">
      <button type="button" className="btn-secondary text-sm" disabled={disabled || Boolean(incomplete)}
        onClick={onPreview} aria-label={`Preview ${family.label} report`}>Preview</button>
      <label className="text-sm">Setting name{" "}
        <input value={name} maxLength={80} disabled={disabled} onChange={(event) => setName(event.target.value)} />
      </label>
      <button type="button" className="btn-secondary text-sm" disabled={disabled || saveBlocked || Boolean(incomplete) || !name.trim()}
        onClick={() => onSave(name.trim(), () => setName(""))} aria-label={`Save ${family.label} report setting`}>
        Save setting</button>
    </div>
    {incomplete && <p className="mt-1 text-xs" role="status">{incomplete}</p>}
  </details>;
}

// core/report_settings.in_period: a source with no event date is never narrowed; a dated record with no usable date
// is left out of a bounded period.
function undatedNote(family) {
  const undated = (family.sources || []).filter((source) => source.readable && !(source.date_fields || []).length);
  const named = undated.map((source) => source.label).join(", ");
  const sources = undated.length ? ` A period does not narrow ${named}: ${undated.length === 1 ? "it has" : "they have"} no event date.` : "";
  return `${sources} A record with no date is left out when a period is chosen.`;
}

export function PreviewResult({ preview }) {
  const period = preview?.context?.period;
  const view = preview?.context?.view;
  const summary = view?.view === "summary";
  return <section className="mt-3 rounded-lg border border-equine-hairline p-3 text-sm" aria-label="Report preview" aria-live="polite">
    <p className="font-semibold text-equine-ink">Preview: {preview.row_count} {summary ? "summary rows" : "rows"}</p>
    {period && <p>Period: {period.label}{period.start_local ? ` (${period.start_local} to ${period.end_local})` : ""}; time zone {period.timezone}</p>}
    {preview?.context?.as_of && <p>As of {preview.context.as_of}</p>}
    {view && <p>View: {view.view === "summary" ? "Summary" : "Detail"}{view.group_by ? `, grouped by ${view.group_by}` : ""}</p>}
    {preview?.context?.coverage_state === "partial_due_to_source_cap" && <p>This is a partial report, limited to 2,000 matching records per source.</p>}
    {preview.skipped_sources?.length > 0 && <p>Sources you cannot access are left out.</p>}
    {(preview.sections || []).map((section) => <div key={section.title} className="mt-2 overflow-x-auto">
      <p className="text-equine-ink">{section.title}: {section.row_count} rows{section.row_count > (section.rows || []).length ? `, first ${(section.rows || []).length} shown` : ""}</p>
      {(section.rows || []).length > 0 && <table className="mt-1 text-xs">
        <thead><tr>{section.columns.map((column) => <th key={column} scope="col" className="pr-3 text-left">{column}</th>)}</tr></thead>
        <tbody>{section.rows.map((row, index) => <tr key={index}>{section.columns.map((column) => <td key={column} className="pr-3">{formatCell(row[column])}</td>)}</tr>)}</tbody>
      </table>}
    </div>)}
  </section>;
}

function formatCell(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export function SavedSettings({ items, families, disabled, onUse, onDelete }) {
  const [confirming, setConfirming] = React.useState(null);
  const label = (key) => families.find((family) => family.key === key)?.label || key;
  return <section className="mt-4 rounded-xl border border-equine-hairline p-4" aria-labelledby="saved-report-settings-title">
    <h3 id="saved-report-settings-title" className="font-semibold text-equine-ink">Saved report settings</h3>
    <p className="mt-1 text-xs text-equine-inkMuted">A saved setting keeps your choices, never the records. Each run uses your access at that time. Only you can see your saved settings for this facility.</p>
    {items.length === 0 ? <p className="mt-2 text-sm">No saved settings yet.</p>
      : <ul className="mt-2 space-y-2">{items.map((item) => <li key={item.id} className="flex flex-wrap items-center gap-2 text-sm">
        <span className="text-equine-ink">{item.name}</span>
        <span className="text-equine-inkMuted">{label(item.definition?.family)}</span>
        {!item.readable && <span className="text-equine-inkMuted">(no sources you can read now)</span>}
        {item.readable && !applicableHere(item.definition) && <span className="text-equine-inkMuted">(has filters this page cannot apply)</span>}
        <button type="button" className="btn-secondary text-xs" disabled={disabled || !item.readable || !applicableHere(item.definition)}
          onClick={() => onUse(item)} aria-label={`Use report setting ${item.name}`}>Use</button>
        {confirming === item.id
          ? <>
            <button type="button" className="btn-secondary text-xs" disabled={disabled}
              onClick={() => { setConfirming(null); onDelete(item); }} aria-label={`Confirm delete ${item.name}`}>Confirm delete</button>
            <button type="button" className="btn-secondary text-xs" onClick={() => setConfirming(null)}
              aria-label={`Keep report setting ${item.name}`}>Keep</button>
          </>
          : <button type="button" className="btn-secondary text-xs" disabled={disabled}
            onClick={() => setConfirming(item.id)} aria-label={`Delete report setting ${item.name}`}>Delete</button>}
      </li>)}</ul>}
  </section>;
}
