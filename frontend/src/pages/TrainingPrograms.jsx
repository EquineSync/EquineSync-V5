import React, { useCallback, useEffect, useRef, useState } from "react";
import { Card, PageHeader } from "../components/Primitives";
import { ProgramTerms, TermsFields } from "../features/trainingPrograms/ProgramTerms";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { api } from "../lib/api";
import {
  STATUS, TRAINER_ROLES, actorKind, dateLabel, emptyTerms, formOf, newRequestId, refusal, termsBody, termsProblem, uncertain,
} from "../lib/trainingPrograms";

// FF-13-R001 C2: the program editor. A program is the trainer's reusable offer (backend/core/training_programs.py):
// management and a program's own trainer create it, change its terms (a new terms version; the old stay readable),
// publish a draft, archive it, and apply or discard a delegate's draft terms. A delegate reads their delegators'
// programs and writes drafts only. Every write carries a request id; an answer that doesn't say whether it landed
// keeps that id and the body as sent, and Check Again sends them again, which the server replays rather than repeats.

const ENDPOINT = "/training-programs";
const at = (id, action) => `${ENDPOINT}/${encodeURIComponent(id)}/${action}`;
const UNCLEAR = {
  create: "the program was saved", terms: "the terms were saved", publish: "the program was published",
  archive: "the program was archived", apply: "the draft was applied", discard: "the draft was discarded",
};
const ARCHIVE_LINE = "Horses already in it keep their terms. A proposal not yet accepted can't be accepted, and no horse can be enrolled in it again.";

const isProgram = (row) => Boolean(row && typeof row.id === "string" && Number.isInteger(row.version)
  && Number.isInteger(row.terms_version) && row.terms && STATUS[row.status]);

// Who the trainers are, by id, and the ones a new program may name when there is a choice to make: management
// names a current trainer or barn manager (the staff directory); a delegate names a trainer who delegated to them,
// when more than one did (their own live delegations). A list that can't be read gives no names and no choice.
function peopleOf(kind, data, me) {
  if (kind === "management") {
    const trainers = (Array.isArray(data?.items) ? data.items : [])
      .filter((row) => row?.id && TRAINER_ROLES.includes(row.role))
      .map((row) => ({ id: row.id, name: row.full_name || row.email || "Unnamed" }));
    return { names: Object.fromEntries(trainers.map((t) => [t.id, t.name])), choices: trainers };
  }
  if (kind === "delegate") {
    const live = (Array.isArray(data?.delegations) ? data.delegations : []).filter((row) => row?.live && row.to_user_id === me
      && row.from_user_id && row.from_role === "trainer" && (row.capabilities || []).includes("training:write"));
    const byId = new Map(live.map((row) => [row.from_user_id, row.from_name || "Your trainer"]));
    const trainers = [...byId].map(([id, name]) => ({ id, name }));
    return { names: Object.fromEntries(byId), choices: trainers.length > 1 ? trainers : null };
  }
  return { names: {}, choices: null };
}

export default function TrainingPrograms() {
  const { user, requestConfig, capture, locked } = useOperationalContext();
  const me = user?.id;
  const kind = actorKind(user);
  const [phase, setPhase] = useState("loading");
  const [items, setItems] = useState([]);
  const [people, setPeople] = useState({ names: {}, choices: null });
  const [editing, setEditing] = useState(null); // { key, program, form, trainer }
  const [archiving, setArchiving] = useState(null);
  const [pending, setPending] = useState(null); // { key, method, url, body, done } sent, with no clear answer
  const [sending, setSending] = useState(null);
  const [problem, setProblem] = useState(null);
  const [notice, setNotice] = useState("");
  const writing = useRef(false);
  const sequence = useRef(0);

  const load = useCallback(async (keepProblem = false) => {
    const current = capture();
    if (!current() || writing.current) return;
    const attempt = ++sequence.current;
    const accepts = () => attempt === sequence.current && current();
    setPhase("loading");
    setEditing(null);
    setArchiving(null);
    if (!keepProblem) { setProblem(null); setNotice(""); }
    try {
      const names = kind === "management" ? api.get("/staff-portal/staff-directory", requestConfig).catch(() => null)
        : kind === "delegate" ? api.get("/delegations", requestConfig).catch(() => null) : Promise.resolve(null);
      const [named, { data }] = await Promise.all([names, api.get(ENDPOINT, requestConfig)]);
      if (!accepts()) return;
      if (!Array.isArray(data?.items) || !data.items.every(isProgram)) throw new Error("Unexpected programs answer");
      setItems(data.items);
      setPeople(peopleOf(kind, named?.data, me));
      setPhase("ready");
    } catch (err) {
      if (!accepts()) return;
      const status = err?.response?.status;
      setPhase(status === 403 ? "refused" : status === 404 ? "off" : "error");
    }
  }, [capture, kind, me, requestConfig]);

  useEffect(() => { load(); }, [load]);

  const pendingFor = (key) => pending?.key === key;
  const busy = Boolean(sending || pending);

  async function send(key, method, url, fields, done) {
    const current = capture();
    if (!current() || writing.current) return;
    const resend = pendingFor(key);
    const body = resend ? pending.body : { ...fields, request_id: newRequestId() };
    const said = resend ? pending.done : done;
    writing.current = true;
    setSending(key);
    setProblem(null);
    setNotice("");
    try {
      const { data } = await api[method](url, body, requestConfig);
      if (!current()) return;
      setPending(null);
      setEditing(null);
      setArchiving(null);
      if (isProgram(data)) {
        setItems((rows) => (rows.some((row) => row.id === data.id)
          ? rows.map((row) => (row.id === data.id ? data : row)) : [...rows, data]));
        setNotice(said);
      } else {
        writing.current = false;
        load();
      }
    } catch (err) {
      if (!current()) return;
      if (uncertain(err)) {
        setPending({ key, method, url, body, done: said });
        setProblem(`We couldn't confirm ${UNCLEAR[key.split(":")[0]]}. Check Again sends the same request, and the server won't apply it twice.`);
      } else {
        setPending(null);
        setProblem(refusal(err, "This could not be saved."));
        if (err.response.status === 409) { writing.current = false; load(true); } // the record moved on: read it again
      }
    } finally {
      writing.current = false;
      if (current()) setSending(null);
    }
  }

  function startEditing(key, program) {
    const ownDraft = kind === "delegate" && program?.draft_terms && program.draft_by_user_id === me;
    setEditing({ key, program, form: program ? formOf(ownDraft ? program.draft_terms : program.terms) : emptyTerms, trainer: "" });
    setArchiving(null);
    setProblem(null);
    setNotice("");
  }

  function save(event) {
    event.preventDefault();
    if (!editing) return;
    const { key, program, form, trainer } = editing;
    if (!pendingFor(key)) {
      const choose = !program && people.choices && !trainer
        ? (kind === "management" ? "Choose the program's trainer." : "Choose the trainer this draft is for.") : null;
      const wrong = termsProblem(form) || choose;
      if (wrong) { setProblem(wrong); return; }
    }
    if (!program) {
      send(key, "post", ENDPOINT, { ...termsBody(form), ...(trainer ? { trainer_user_id: trainer } : {}) },
        kind === "delegate" ? "Draft saved. It isn't published until the trainer publishes it." : "Program created.");
    } else {
      const draft = kind === "delegate" && program.status === "active";
      send(key, "put", at(program.id, "terms"), { ...termsBody(form), version: program.version },
        draft ? "Draft saved. The live terms stay until the trainer applies it." : "Terms saved.");
    }
  }

  // The signed-in person or barn changed under the page (hooks/useOperationalRecovery): nothing more is read or sent.
  if (locked) return <p role="status">Training programs are locked. Reopen this page after signing in.</p>;
  const creating = editing && !editing.program;
  return (
    <div className="mx-auto max-w-4xl space-y-6 px-4 py-8 sm:px-6">
      <PageHeader eyebrow="Training" title="Training Programs" />
      {phase === "loading" && <p role="status">Loading training programs…</p>}
      {phase === "refused" && <p role="alert">You do not have access to training programs.</p>}
      {phase === "off" && <p role="status">Training programs are unavailable.</p>}
      {phase === "error" && (
        <p role="alert">Could not load training programs.{" "}
          <button type="button" className="btn-secondary" onClick={() => load()}>Try Again</button></p>
      )}
      {problem && <p role="alert">{problem}</p>}
      {notice && <p role="status">{notice}</p>}
      {phase === "ready" && (
        <>
          {creating ? (
            <Card hover={false}>
              <ProgramForm title="New Program" editing={editing} setEditing={setEditing} onSubmit={save}
                locked={pendingFor(editing.key)} sending={sending === editing.key}
                label={kind === "delegate" ? "Save Draft" : "Create Program"} trainers={people.choices}
                disabled={busy && !pendingFor(editing.key)} />
            </Card>
          ) : (
            <button type="button" className="btn-primary" disabled={busy} onClick={() => startEditing("create:new", null)}>
              New Program
            </button>
          )}
          {items.length === 0 && !creating && <p>No programs yet.</p>}
          <ul className="grid gap-4" aria-label="Programs">
            {items.map((program) => (
              <li key={program.id}>
                <ProgramCard program={program} kind={kind} me={me} names={people.names} editing={editing}
                  setEditing={setEditing} startEditing={startEditing} save={save} archiving={archiving}
                  setArchiving={setArchiving} send={send} pendingFor={pendingFor} sending={sending} busy={busy} />
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function ProgramForm({ title, editing, setEditing, onSubmit, locked, sending, label, trainers, disabled }) {
  return (
    <form className="grid gap-3" onSubmit={onSubmit} aria-label={title}>
      <h2 className="font-serif text-xl text-equine-ink">{title}</h2>
      <TermsFields form={editing.form} locked={locked} trainers={trainers} trainer={editing.trainer}
        onChange={(form) => setEditing({ ...editing, form })} onTrainer={(trainer) => setEditing({ ...editing, trainer })} />
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="btn-primary" disabled={disabled || sending}>
          {sending ? "Saving…" : locked ? "Check Again" : label}
        </button>
        {!locked && <button type="button" className="btn-secondary" disabled={sending} onClick={() => setEditing(null)}>Cancel</button>}
      </div>
    </form>
  );
}

function ProgramCard({ program, kind, me, names, editing, setEditing, startEditing, save, archiving, setArchiving, send,
  pendingFor, sending, busy }) {
  const actor = kind !== "delegate";
  const open = program.status !== "archived";
  const trainer = names[program.trainer_user_id];
  const waitingOn = trainer || "the trainer";
  const button = (key, label, onClick, primary = false) => (
    <button type="button" className={primary ? "btn-primary" : "btn-secondary"}
      disabled={(busy && !pendingFor(key)) || sending === key} onClick={onClick}>
      {sending === key ? "Saving…" : pendingFor(key) ? "Check Again" : label}
    </button>
  );
  const editKey = "terms:" + program.id;
  const earlier = [...(program.earlier_terms || [])].reverse();
  const ownDraft = program.draft_by_user_id === me;
  return (
    <Card hover={false}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-serif text-xl text-equine-ink">{program.terms.name}</h2>
        <p className="text-sm text-equine-inkMuted">{STATUS[program.status]} · Terms version {program.terms_version}</p>
      </div>
      {trainer && program.trainer_user_id !== me && <p className="text-sm text-equine-inkMuted">Trainer: {trainer}</p>}
      {kind === "delegate" && program.status === "draft" && (
        <p className="text-sm text-equine-inkMuted">Not published yet. Waiting for {waitingOn} to publish it.</p>
      )}
      {editing?.key === editKey ? (
        <div className="mt-3">
          <ProgramForm title="Edit Terms" editing={editing} setEditing={setEditing} onSubmit={save}
            locked={pendingFor(editKey)} sending={sending === editKey} disabled={busy && !pendingFor(editKey)}
            label={kind === "delegate" ? "Save Draft" : "Save Terms"} />
        </div>
      ) : (
        <ProgramTerms terms={program.terms} testId={"training-program-terms-" + program.id} />
      )}
      {program.draft_terms && (
        <section className="mt-3 rounded border border-equine-hairline p-3" aria-label={"Draft terms for " + program.terms.name}>
          <h3 className="font-serif text-base text-equine-ink">Draft Terms</h3>
          <ProgramTerms terms={program.draft_terms} />
          {kind === "delegate" && <p className="mt-2 text-sm text-equine-inkMuted">Not live yet. Waiting for {waitingOn} to apply it.</p>}
          <div className="mt-2 flex flex-wrap gap-2">
            {actor && button("apply:" + program.id, "Apply Draft", () => send("apply:" + program.id, "post",
              at(program.id, "draft-terms/decision"), { decision: "apply", version: program.version }, "Draft applied."), true)}
            {(actor || ownDraft) && button("discard:" + program.id, "Discard Draft", () => send("discard:" + program.id, "post",
              at(program.id, "draft-terms/decision"), { decision: "discard", version: program.version }, "Draft discarded."))}
          </div>
        </section>
      )}
      {open && editing?.key !== editKey && (
        archiving === program.id ? (
          <div className="mt-3 grid gap-2" role="group" aria-label={"Archive " + program.terms.name}>
            <p>{ARCHIVE_LINE}</p>
            <div className="flex flex-wrap gap-2">
              {button("archive:" + program.id, "Confirm Archive", () => send("archive:" + program.id, "post",
                at(program.id, "archive"), { version: program.version }, "Program archived."), true)}
              {!pendingFor("archive:" + program.id) && (
                <button type="button" className="btn-secondary" disabled={sending === "archive:" + program.id}
                  onClick={() => setArchiving(null)}>Cancel</button>
              )}
            </div>
          </div>
        ) : (
          <div className="mt-3 flex flex-wrap gap-2">
            {button(editKey, "Edit Terms", () => startEditing(editKey, program))}
            {actor && program.status === "draft" && button("publish:" + program.id, "Publish Program",
              () => send("publish:" + program.id, "post", at(program.id, "publish"), { version: program.version }, "Program published."), true)}
            {actor && (
              <button type="button" className="btn-secondary" disabled={busy}
                onClick={() => { setEditing(null); setArchiving(program.id); }}>Archive Program</button>
            )}
          </div>
        )
      )}
      {earlier.length > 0 && (
        <section className="mt-4" aria-label={"Earlier terms for " + program.terms.name}>
          <h3 className="font-serif text-base text-equine-ink">Earlier Terms</h3>
          <ul className="grid gap-3">
            {earlier.map((row) => (
              <li key={row.terms_version}>
                <p className="text-sm text-equine-inkMuted">Terms version {row.terms_version}, replaced {dateLabel(row.replaced_at)}</p>
                <ProgramTerms terms={row.terms} />
              </li>
            ))}
          </ul>
        </section>
      )}
    </Card>
  );
}
