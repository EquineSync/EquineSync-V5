import React, { useState } from "react";
import { Card } from "./Primitives";
import RiderEvidenceRead from "./RiderEvidenceRead";
import { newProgramKey, ProgramCommandStatus, useProgramCommand } from "../hooks/useProgramCommand";

import { categories, pickCatalog } from "../lib/riderPrograms";

const step = category => ({ id: newProgramKey(), name: "", category });
const level = () => ({ id: newProgramKey(), name: "", steps: [step("riding")] });
const blank = () => ({ name: "", discipline: "", details: "", levels: [{ ...level(), steps: ["care", "grooming", "tack_management"].map(step) }] });
const replace = (rows, i, value) => rows.map((row, j) => i === j ? value : row);

function earlier(rows, index) {
  const moved = [...rows];
  [moved[index - 1], moved[index]] = [rows[index], rows[index - 1]];
  return moved;
}

function Editor({ programs, starters, refresh, onExpiry }) {
  const [selected, select] = useState("");
  const [draft, setDraft] = useState(blank);
  const [dirty, setDirty] = useState(false);
  const saved = programs.find(p => p.program_id === selected);
  const command = useProgramCommand(refresh, onExpiry);
  const choose = id => {
    select(id);
    setDraft(programs.find(p => p.program_id === id)?.definition || blank());
    setDirty(false);
  };
  const edit = change => { setDraft(change); setDirty(true); };
  const editLevel = (i, value) => edit({ ...draft, levels: replace(draft.levels, i, value) });
  if (command.refused) return <p role="status">Rider programs are unavailable.</p>;
  return <form onSubmit={event => {
    event.preventDefault();
    command.save(saved ? `/rider-programs/${saved.program_id}/revisions` : "/rider-programs",
      { expected_version: saved?.revision || 0, definition: draft });
  }}>
    <fieldset disabled={command.blocked} className="space-y-3">
      {!dirty && starters.map(starter => <button type="button" className="btn-secondary" key={starter.id + "/" + starter.version}
        onClick={() => command.save("/rider-programs/copy-starter", { expected_version: 0, starter_id: starter.id, starter_version: starter.version })}>
        Copy {starter.name} · version {starter.version}</button>)}
      <label>Program to edit <select value={selected} disabled={dirty} onChange={e => choose(e.target.value)}>
        <option value="">New custom program</option>
        {programs.map(p => <option key={p.program_id} value={p.program_id}>{p.definition.name} · revision {p.revision}</option>)}
      </select></label>
      <label className="block">Program name <input required maxLength={160} value={draft.name} onChange={e => edit({ ...draft, name: e.target.value })} /></label>
      <label className="block">Discipline <input required maxLength={160} value={draft.discipline} onChange={e => edit({ ...draft, discipline: e.target.value })} /></label>
      <label className="block">Program details <textarea maxLength={2000} value={draft.details || ""} onChange={e => edit({ ...draft, details: e.target.value })} /></label>
      <p>Include care, grooming and tack management among the horsemanship steps.</p>
      {draft.levels.map((item, i) => <fieldset key={item.id} className="border p-3 space-y-2">
        <legend>Level {i + 1}</legend>
        <label>Level {i + 1} name <input required maxLength={160} value={item.name} onChange={e => editLevel(i, { ...item, name: e.target.value })} /></label>
        {item.steps.map((s, j) => {
          const update = fields => editLevel(i, { ...item, steps: replace(item.steps, j, { ...s, ...fields }) });
          return <div key={s.id} className="flex flex-wrap gap-2">
            <label>Step {j + 1} name <input required maxLength={160} value={s.name} onChange={e => update({ name: e.target.value })} /></label>
            <label>Step {j + 1} category <select value={s.category} onChange={e => update({ category: e.target.value })}>
              {Object.entries(categories).map(([k, v]) => <option value={k} key={k}>{v}</option>)}</select></label>
            {j > 0 && <button type="button" onClick={() => editLevel(i, { ...item, steps: earlier(item.steps, j) })}>Move step {j + 1} earlier</button>}
            <button type="button" disabled={item.steps.length === 1} onClick={() => editLevel(i, { ...item, steps: item.steps.filter(x => x.id !== s.id) })}>Remove step {j + 1}</button>
          </div>;
        })}
        <button className="btn-secondary" type="button" disabled={item.steps.length >= 40} onClick={() => editLevel(i, { ...item, steps: [...item.steps, step("riding")] })}>Add step</button>{" "}
        {i > 0 && <button type="button" onClick={() => edit({ ...draft, levels: earlier(draft.levels, i) })}>Move level {i + 1} earlier</button>}
        <button type="button" disabled={draft.levels.length === 1} onClick={() => edit({ ...draft, levels: draft.levels.filter(l => l.id !== item.id) })}>Remove level {i + 1}</button>
      </fieldset>)}
      <button className="btn-secondary" type="button" disabled={draft.levels.length >= 20} onClick={() => edit({ ...draft, levels: [...draft.levels, level()] })}>Add level</button>
      {dirty && <p role="status">Unsaved changes</p>}
      <button className="btn-primary" disabled={!dirty}>Save program revision</button>{" "}
      {dirty && <button type="button" onClick={() => choose(selected)}>Discard changes</button>}
    </fieldset>
    <ProgramCommandStatus command={command} refresh={refresh} />
  </form>;
}

export default function RiderProgramEditor({ read }) {
  const [epoch, setEpoch] = useState(0);
  const refresh = () => setEpoch(n => n + 1);
  return <Card><h2 className="font-display text-2xl">Rider programs</h2>
    <RiderEvidenceRead key={epoch} {...read} path="/rider-programs" pick={pickCatalog} label="Rider programs">{catalog =>
      <Editor programs={catalog.programs} starters={catalog.starters} refresh={refresh} onExpiry={read.onExpiry} />}</RiderEvidenceRead>
  </Card>;
}
