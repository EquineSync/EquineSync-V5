import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { isRecord, isText, isTextList } from "../hooks/useWidgetRead";
import { Card } from "./Primitives";
import RiderEvidenceRead from "./RiderEvidenceRead";

const labels = {
  event_result: "Event result", lesson_completed_by_trainer: "Completed lesson", self_report: "Self-report",
  rider_self_report: "Rider self-report", trainer_record: "Trainer record", show_office_results: "Show office results",
  trainer_observed: "Trainer observation", official_results_page: "Official results page",
  score: "Score", time_seconds: "Time (seconds)", placing: "Placing", class_size: "Class size",
  faults: "Faults", trainer_rating: "Trainer rating", outcome: "Outcome",
};
const label = key => Object.prototype.hasOwnProperty.call(labels, key) ? labels[key] : (key ? key.replaceAll("_", " ") : "Not recorded");
const recordLabel = piece => `${piece.title || label(piece.kind)} · ${piece.date || "Date unknown"}`;
function labelsByRecord(pieces) {
  const matchingKeys = new Map();
  for (const piece of pieces) {
    const name = recordLabel(piece);
    if (!matchingKeys.has(name)) matchingKeys.set(name, []);
    matchingKeys.get(name).push(piece.key);
  }
  const names = new Map();
  for (const [name, keys] of matchingKeys) {
    keys.forEach((key, index) => names.set(key, keys.length === 1
      ? name : `${name} · record ${index + 1} of ${keys.length}`));
  }
  return names;
}
const source = piece => [label(piece.source?.kind), piece.source?.reference].filter(Boolean).join(" · ");
const measurements = ["outcome", "placing", "class_size", "score", "time_seconds", "faults", "trainer_rating"];
const textList = value => Array.isArray(value) && isTextList(value);
function isPiece(piece) {
  return isRecord(piece) && typeof piece.key === "string" && typeof piece.kind === "string" &&
    [piece.title, piece.discipline, piece.division, piece.date, piece.source?.kind, piece.source?.reference].every(isText) &&
    isRecord(piece.values) && measurements.every(field => isText(piece.values[field]) || Number.isFinite(piece.values[field])) &&
    isTextList(piece.unknown) && isTextList(piece.not_applicable) &&
    (piece.withheld === undefined || (textList(piece.withheld) &&
      piece.withheld.every(field => piece.kind === "lesson_completed_by_trainer" && field === "trainer_rating")));
}

function isComparison(answer, riderId, selected) {
  if (answer?.rider_id !== riderId || !Array.isArray(answer.groups) || !isTextList(answer.notes)) return false;
  const validGroups = answer.groups.every(group => isRecord(group) && typeof group.discipline === "string" &&
    typeof group.kind === "string" && textList(group.fields) && Array.isArray(group.pieces) &&
    group.pieces.length > 0 && group.pieces.every(isPiece));
  if (!validGroups) return false;
  const keys = answer.groups.flatMap(group => group.pieces.map(piece => piece.key));
  return keys.length === selected.length && selected.every(key => keys.includes(key));
}
const valueOf = (piece, field) => {
  if (piece.withheld?.includes(field)) return "Not shown to you";
  if (piece.not_applicable?.includes(field)) return "Not applicable";
  const value = piece.values?.[field];
  if (piece.unknown?.includes(field) || value == null) return "Unknown";
  return typeof value === "string" ? label(value) : value;
};

function Comparison({ data, recordNames }) {
  const heading = useRef(null);
  useEffect(() => { heading.current?.focus(); }, []);
  return <section className="mt-6">
    <h3 className="font-display text-xl" ref={heading} tabIndex={-1}>Comparison</h3>
    {data.groups.map(group => {
      const caption = `${group.discipline} · ${label(group.kind)}`;
      const rows = [["Date", p => p.date || "Unknown"], ["Source", source],
        ...group.fields.filter(key => measurements.includes(key)).map(key => [label(key), p => valueOf(p, key)])];
      return <div key={caption} className="overflow-x-auto mb-4"><table className="w-full text-left">
        <caption className="text-left font-semibold py-2">{caption}</caption>
        <thead><tr><th scope="col">Recorded detail</th>{group.pieces.map(p => <th key={p.key} scope="col">{recordNames.get(p.key)}</th>)}</tr></thead>
        <tbody>{rows.map(([name, render]) => <tr key={name} className="border-t border-equine-hairline">
          <th scope="row" className="py-2">{name}</th>{group.pieces.map(p => <td key={p.key}>{render(p)}</td>)}
        </tr>)}</tbody>
      </table></div>;
    })}
    {data.notes?.map(note => <p key={note} className="text-equine-inkMuted">{note}</p>)}
  </section>;
}

function Pieces({ data, riderId, base, staff, config, onExpiry }) {
  const recordNames = useMemo(() => labelsByRecord(data.pieces), [data.pieces]);
  const [selected, setSelected] = useState([]);
  const [submitted, setSubmitted] = useState(null);
  const compareConfig = useMemo(() => ({ ...config, params: { select: submitted?.join(",") } }), [config, submitted]);
  const pick = useCallback(answer => isComparison(answer, riderId, submitted) ? answer : null, [riderId, submitted]);
  const toggle = key => {
    setSubmitted(null);
    setSelected(keys => keys.includes(key) ? keys.filter(item => item !== key) : [...keys, key]);
  };
  const emptyHistory = staff ? "No recorded history for this rider." : "No recorded history is available to you for this rider.";
  return <>
    {data.note && <p className="text-equine-inkMuted">{data.note}</p>}
    {data.gaps.map(gap => <p key={gap}>{gap}</p>)}
    {data.pieces.length === 0 ? <p>{data.gaps.length ? "No recorded history is shown here for this rider." : emptyHistory}</p> : <>
      <fieldset><legend className="font-semibold mt-4">Choose two records to compare</legend>
        <ul>{data.pieces.map(piece => <li key={piece.key} className="py-3 border-b border-equine-hairline">
          <label className="inline-flex gap-2 items-center">
            <input type="checkbox" checked={selected.includes(piece.key)} disabled={selected.length === 2 && !selected.includes(piece.key)}
              onChange={() => toggle(piece.key)} />
            {recordNames.get(piece.key)}
          </label>
          <p>{piece.discipline || "Discipline not recorded"} · {label(piece.kind)}</p>
          <p>Source · {source(piece)}</p>
          {piece.division && <p>Division · {piece.division}</p>}
          {typeof piece.published === "boolean" && <p>{!piece.published ? "Unpublished"
            : piece.published_is_current === false ? "Changes since publication" : "Published"}</p>}
          <dl className="flex flex-wrap gap-x-4">{measurements.filter(field =>
            piece.values?.[field] != null || piece.unknown?.includes(field) || piece.not_applicable?.includes(field) ||
            piece.withheld?.includes(field)
          ).map(field =>
            <div key={field}><dt className="inline">{label(field)} · </dt><dd className="inline">{valueOf(piece, field)}</dd></div>)}</dl>
        </li>)}</ul>
      </fieldset>
      <button className="btn-secondary mt-4" type="button" disabled={selected.length !== 2 || submitted !== null}
        onClick={() => setSubmitted([...selected])}>Compare selected records</button>
    </>}
    {submitted && <RiderEvidenceRead path={base + "/history/compare"} pick={pick} config={compareConfig} onExpiry={onExpiry}
      label="Comparison">{answer => <Comparison data={answer} recordNames={recordNames} />}</RiderEvidenceRead>}
  </>;
}

export default function RiderHistory({ riderId, base, staff, config, onExpiry }) {
  const pick = useCallback(data => data?.rider_id === riderId && Array.isArray(data.pieces) &&
    data.pieces.every(isPiece) && textList(data.gaps) && isText(data.note) ? data : null, [riderId]);
  return <Card>
    <h2 className="font-display text-2xl">Recorded history</h2>
    <RiderEvidenceRead path={base + "/history"} pick={pick} config={config} onExpiry={onExpiry} label="Rider history">
      {data => <Pieces {...{ data, riderId, base, staff, config, onExpiry }} />}
    </RiderEvidenceRead>
  </Card>;
}
