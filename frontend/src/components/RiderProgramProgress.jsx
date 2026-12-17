import React, { useState } from "react";
import { barnDate } from "../lib/barnTime";
import { Link } from "react-router-dom";
import { Card } from "./Primitives";
import RiderEvidenceRead from "./RiderEvidenceRead";
import { categories, pickHistory, pickPrograms, pickProgress } from "../lib/riderPrograms";
import { ProgramCommandStatus, useProgramCommand } from "../hooks/useProgramCommand";

function EnrollmentForm({ programs, current, enroll }) {
  const [pid, select] = useState("");
  const [levelId, setLevelId] = useState("");
  const program = programs.find(p => p.program_id === pid);
  return <fieldset className="space-y-2"><legend>{current ? "Change enrollment" : "Enroll rider"}</legend>
    <Link className="underline" to="/rider-profiles?view=programs">Create or edit rider programs</Link>
    {programs.length ? <>
      <label className="block">Program revision <select value={pid} onChange={e => { select(e.target.value); setLevelId(""); }}>
        <option value="">Choose a program</option>
        {programs.map(p => <option key={p.program_id} value={p.program_id}>{p.definition.name} · revision {p.revision}</option>)}
      </select></label>
      {program && <label className="block">Starting level <select value={levelId} onChange={e => setLevelId(e.target.value)}>
        <option value="">Choose a level</option>
        {program.definition.levels.map(l => <option key={l.id} value={l.id}>{l.name}</option>)}
      </select></label>}
      {pid && <p role="status">Enrollment selection is unsaved.{current && " A new enrollment starts with no completed steps. Prior marks remain in history."}</p>}
      <button type="button" className="btn-primary" disabled={!levelId} onClick={() => enroll({ program_id: pid, revision: program.revision, level_id: levelId })}>
        {current ? "Start replacement enrollment" : "Confirm enrollment"}</button>
    </> : <p>Create a program to enroll this rider.</p>}
  </fieldset>;
}

// Preserve the trainer's exact sequence when riding and horsemanship steps alternate.
function stepSections(steps) {
  const sections = [];
  steps.forEach((step, index) => {
    const name = step.category === "riding" ? "Riding" : "Horsemanship";
    if (sections.at(-1)?.name !== name) sections.push({ name, start: index + 1, steps: [] });
    sections.at(-1).steps.push(step);
  });
  return sections;
}

function EnrollmentDetail({ row, act, zone }) {
  const levels = row.definition.levels;
  const index = levels.findIndex(l => l.id === row.level_id);
  const next = levels[index + 1];
  const names = Object.fromEntries(levels.map(l => [l.id, l.name]));
  return <>
    <h3 className="font-display text-xl">Progress in {row.definition.name}</h3>
    <p>{row.trainer_name} · {row.definition.discipline} · Revision {row.revision}</p>
    {row.definition.details && <p>{row.definition.details}</p>}
    <p>{row.ended_at ? "Last level" : "Current level"} · {names[row.level_id]}</p>
    {levels.map(l => <section key={l.id}><h4 className="font-semibold">{l.name}</h4>
      {stepSections(l.steps).map(group => <div key={group.start}><h5>{group.name}</h5><ol start={group.start} className="list-decimal pl-6">
      {group.steps.map(s => {
        const mark = row.marks.find(m => m.step_id === s.id);
        return <li key={s.id}>{s.name}{s.category !== "riding" && " · " + categories[s.category]}{" "}
          {mark ? <>· Completed <time dateTime={mark.at}>{barnDate(mark.at, zone) || mark.at}</time> by {mark.trainer_name}</> :
            act && l.id === row.level_id ? <button type="button" className="btn-secondary" onClick={() => act("mark", { step_id: s.id })}>Mark {s.name} complete</button> : "· Incomplete"}
        </li>;
      })}
    </ol></div>)}</section>)}
    <h4 className="font-semibold">Enrollment history</h4>
    <ol>{row.events.filter(event => event.kind !== "marked").map((event, i) => <li key={i}>
      <time dateTime={event.at}>{barnDate(event.at, zone) || event.at}</time> · {event.trainer_name} · {
        event.kind === "advanced" ? `Advanced to ${names[event.level_id]}` :
          event.kind === "enrolled" ? `Enrolled at ${names[event.level_id]}` : "Enrollment ended"}
    </li>)}</ol>
    {act && next && <button type="button" className="btn-secondary" onClick={() => act("advance", { level_id: next.id })}>Advance to {next.name}</button>}
  </>;
}

function Progress({ data, base, read, refresh, history, zone }) {
  const { current, can_manage: manages } = data;
  const command = useProgramCommand(refresh, read.onExpiry);
  const act = (action, fields) => command.save(base + "/" + action, { enrollment_id: current?.id ?? null,
    expected_version: current?.version ?? 0, ...fields });
  if (command.refused) return <p role="status">Rider program is unavailable.</p>;
  return <>
    <fieldset disabled={command.blocked} className="space-y-3"><legend className="sr-only">Assigned program</legend>
      {current ? <EnrollmentDetail row={current} zone={zone} act={manages ? act : undefined} /> : <p>No program is currently assigned.</p>}
      {current?.previous_id && <button type="button" onClick={() => history(current.previous_id)}>View previous enrollment</button>}
      {manages && <RiderEvidenceRead path="/rider-programs" {...read} pick={pickPrograms} label="Trainer programs">{programs =>
        <EnrollmentForm programs={programs} current={current} enroll={fields => act("enroll", fields)} />}</RiderEvidenceRead>}
      <button type="button" onClick={refresh}>Refresh program</button>
    </fieldset>
    <ProgramCommandStatus command={command} refresh={refresh} />
  </>;
}

export default function RiderProgramProgress({ initial, base, read, zone }) {
  const [epoch, setEpoch] = useState(0);
  const [previous, setPrevious] = useState(null);
  const refresh = () => { setPrevious(null); setEpoch(n => n + 1); };
  const show = data => <Progress data={data} read={read} base={base} zone={zone} refresh={refresh} history={setPrevious} />;
  return <Card><h2 className="font-display text-2xl">Rider program</h2>
    {previous ? <><button type="button" onClick={refresh}>Return to current enrollment</button>
      <RiderEvidenceRead key={previous} {...read} path={base + "/history/" + encodeURIComponent(previous)} pick={pickHistory} label="Previous enrollment">{row =>
        <><EnrollmentDetail row={row} zone={zone} />{row.previous_id && <button type="button" onClick={() => setPrevious(row.previous_id)}>View previous enrollment</button>}</>
      }</RiderEvidenceRead></> : epoch > 0 ? <RiderEvidenceRead key={epoch} {...read} path={base} pick={pickProgress} label="Rider program">{show}</RiderEvidenceRead> :
        pickProgress(initial) && show(initial)}
  </Card>;
}
