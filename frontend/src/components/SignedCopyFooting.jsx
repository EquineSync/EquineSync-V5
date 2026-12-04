import React, { useEffect, useRef, useState } from "react";
import SignInAgain from "./SignInAgain";
import { api, fmtDate, fmtDateTime } from "../lib/api";
import { readFailure } from "../lib/readFailure";

// #1747: under a kept signed copy, the barn's management can see which trainers can open it now, and on what footing.
// Founder SC-3t (28 Nov 2026): "Each lesson and place is recorded with who made it, so it can be checked afterwards."
// For each ground the server says the ground, who made it, and who made the tie to the child. The words here follow the
// record and say no more than it does. Only the management of the request's barn is answered; nothing is asked until
// the panel is opened.
export const TITLE = "Trainers who can open the signed copy";
export const NOBODY = "No trainer has a lesson, standing place or training agreement on record that lets them open "
  + "this signed copy now.";
export const NOT_RECORDED = "not recorded";
export const NO_NAME = "name not available";
export const LEFT = "not a current member of this barn";
export const CANNOT_READ = "This couldn't be read right now. Try again in a moment.";
export const NOT_AVAILABLE = "This is no longer available.";
export const DOES_NOT_APPLY = {
  not_kept: "There is no signed copy to open yet.",
  adult: "This list is for a child's agreement. An adult's agreement is opened by the rider's own trainer, through their "
    + "client link, and, when it names a horse, by the horse's own trainers. They are not shown here.",
  lease: "This list is for a child's agreement that names no horse. A lease is opened by the horse's own trainers. "
    + "They are not shown here.",
};
// #1747 PR 2: every open of this signed copy by a trainer, newest first, with the footing the open itself recorded.
export const OPENED_TITLE = "Opened by";
export const OPENED_NOBODY = "No trainer has opened this signed copy.";
export const FOOTING_NOT_RECORDED = "Footing not recorded.";
export const NO_LONGER_HOLDS = "This footing no longer holds.";
export const EARLIER_COPY = "An earlier signed copy of this agreement";
const PART_WORDS = { document: "signed agreement", certificate: "signing certificate" };
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const KIND_WORD = { lesson: "lessons", standing_place: "standing places", agreement: "training agreements" };
// How a lesson was made: the words before the person's name. A place filled from the waiting list is said apart
// (madeWords): the date is when the place was filled, the person is who put the rider on the list.
const MADE = {
  booked: "Booked by",
  approved_request: "Approved by",
  calendar_import: "Imported from a calendar by",
  placed: "Placed by",
};
const AFTER = { approved_request: " (a family's request)" };

const personWords = (person) => {
  const name = person?.name || NO_NAME;
  return person?.here === false ? `${name} (${LEFT})` : name;
};
const onDate = (at) => (at ? ` on ${fmtDate(at)}` : "");

// "Booked by Mia Manager on 20 Nov 2026", or, with no maker on the record, "Booked by: not recorded".
export const whoWords = (lead, who, after = "") => (who?.recorded
  ? `${lead} ${personWords(who.by)}${onDate(who.at)}${after}`
  : `${lead}: ${NOT_RECORDED}${after}`);

const madeWords = (made) => {
  if (made?.how !== "waiting_list") return `${whoWords(MADE[made?.how] || MADE.booked, made, AFTER[made?.how] || "")}.`;
  const listed = made.recorded ? personWords(made.by) : `: ${NOT_RECORDED}`;
  return `Placed from the waiting list${onDate(made.at)}. Put on the list by${made.recorded ? " " : ""}${listed}.`;
};

// What was done to a ground since it was made, where it is on record with who did it. A change the server does not
// name, or a substitution of neither rider nor trainer, says nothing.
// What one substitution did to the rider or the trainer: "substituted", or "restored" (the booked one put back).
const DID = {
  rider: { substituted: "the rider was substituted", restored: "the booked rider was put back" },
  trainer: { substituted: "the trainer was substituted", restored: "the booked trainer was put back" },
};
const capitalized = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const substitutionWords = (change) => {
  if (change.rider === "substituted" && change.trainer === "substituted") return "The rider and the trainer were substituted";
  const parts = [DID.rider[change.rider], DID.trainer[change.trainer]].filter(Boolean);
  return parts.length ? capitalized(parts.join(" and ")) : "";
};
// What the lesson now has, where the record of its substitutions is not complete.
const nowWords = (change) => {
  const parts = [change.rider === "substituted" && "rider", change.trainer === "substituted" && "trainer"].filter(Boolean);
  return parts.length ? `It now has a substitute ${parts.join(" and ")}.` : "It now has the rider and the trainer it was booked with.";
};
export const changeWords = (change) => {
  if (change.kind === "substituted") {
    const did = substitutionWords(change);
    return did ? `${whoWords(`${did} by`, change)}.` : null;
  }
  if (change.kind === "substitutions_incomplete") {
    return `Not every substitution of this lesson is on record. ${nowWords(change)} ${whoWords("The last substitution was made by", change)}.`;
  }
  if (change.kind === "moved") {
    return `${whoWords(`Time changed from ${fmtDateTime(change.from)} to ${fmtDateTime(change.to)} by`, change)}.`;
  }
  if (change.kind === "earlier_moves") {
    return `${change.count} earlier ${change.count === 1 ? "change of time is" : "changes of time are"} on record and not shown.`;
  }
  if (change.kind === "reopened") return `${whoWords("Completion last undone by", change)}.`;
  if (change.kind === "opening_edited") return `${whoWords("Its opening was edited by", change)}.`;
  if (change.kind === "earlier_opening_edits") {
    return `${change.count} earlier ${change.count === 1 ? "edit of its opening is" : "edits of its opening are"} on record and not shown.`;
  }
  return null;
};

export const tieWords = (tie) => {
  if (tie?.kind === "lesson") return "Tied to the child by the lesson itself, which names the child. It was set when the lesson was made.";
  if (tie?.kind === "agreement") return "Tied to the child by the agreement, which names the child.";
  const record = tie?.rider_name ? `the rider record "${tie.rider_name}"` : "a rider record";
  return `Tied to the child by ${record}. ${whoWords("Added by", tie)}.`;
};

export const groundWords = (ground) => {
  if (ground.kind === "lesson") {
    return [`Lesson on ${fmtDateTime(ground.starts_at)}${ground.rider_name ? ` with ${ground.rider_name}` : ""}`,
      madeWords(ground.made)];
  }
  if (ground.kind === "standing_place") {
    const day = WEEKDAYS[ground.weekday] ? `${WEEKDAYS[ground.weekday]}s` : "Every week";
    return [`Standing place: ${day}${ground.start ? ` at ${ground.start}` : ""}${ground.held_from ? `, held from ${fmtDate(ground.held_from)}` : ""}`,
      `${whoWords(MADE.placed, ground.made)}.`];
  }
  const until = ground.in_force_until ? ` until ${fmtDate(ground.in_force_until)}` : "";
  return [`Training agreement in force from ${fmtDate(ground.in_force_from)}${until}`,
    `${whoWords("Proposed by", ground.proposed)}. ${whoWords("Accepted by", ground.accepted)}.`];
};

// Who opened it: the name, marked when no longer a member; with no name on record, said as a trainer's.
const NO_NAME_OPENER = "A trainer whose name is not available";
const openerWords = (person) => (person?.name
  ? personWords(person)
  : `${NO_NAME_OPENER}${person?.here === false ? ` (${LEFT})` : ""}`);

// The footing an open recorded, as its record is now. The tie is said by kind; who made it is the grounds' part.
const openTieWords = (tie) => {
  if (tie?.kind === "lesson") return "Tied to the child by the lesson itself, which names the child.";
  if (tie?.kind === "agreement") return tieWords(tie);
  if (tie?.kind === "rider_record") {
    return `Tied to the child by ${tie.rider_name ? `the rider record "${tie.rider_name}"` : "a rider record"}.`;
  }
  return "";                                       // a tie of no kind these words know: nothing guessed
};
const GONE = { lesson: "a lesson", standing_place: "a standing place", agreement: "a training agreement", horse: "a horse",
  client_link: "a client link" };
const HORSE_BY = { roster: "on the trainer's roster", assignment: "as its assigned trainer" };
export const footingWords = (footing) => {
  if (!footing) return FOOTING_NOT_RECORDED;
  let what;
  if (!footing.found) what = `On ${GONE[footing.ground] || "a record"} that is no longer on record.`;
  else if (footing.ground === "lesson") what = `On a lesson on ${fmtDateTime(footing.starts_at)}.`;
  else if (footing.ground === "standing_place") {
    const day = WEEKDAYS[footing.weekday] ? `${WEEKDAYS[footing.weekday]}s` : "every week";
    what = `On a standing place: ${day}${footing.start ? ` at ${footing.start}` : ""}.`;
  } else if (footing.ground === "agreement") what = `On a training agreement in force from ${fmtDate(footing.in_force_from)}.`;
  else if (footing.ground === "horse") {
    what = `On the horse${footing.horse_name ? ` "${footing.horse_name}"` : ""}${HORSE_BY[footing.by] ? `, ${HORSE_BY[footing.by]}` : ""}.`;
  } else if (footing.ground === "client_link") what = "On a client link with the rider.";
  else return FOOTING_NOT_RECORDED;
  // Only a child's ground has a tie to the child; the horse and the rider's link are the ground itself.
  const tie = openTieWords(footing.tie);
  return tie ? `${what} ${tie}` : what;
};
export const openedWords = (entry) => `${openerWords(entry.by)} opened the ${PART_WORDS[entry.part] || "signed copy"}`
  + `${entry.at ? ` on ${fmtDateTime(entry.at)}` : ""}.`;

export default function SignedCopyFooting({ doc }) {
  const [open, setOpen] = useState(false);
  const [answer, setAnswer] = useState(null);
  // Why the read didn't answer (lib/readFailure): "signedOut" (401), "refused" (403/404) or "failed".
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  // Only the newest read may answer: one that answers after a newer one began, or after the row changed, is dropped.
  const latest = useRef(0);
  // What was read belongs to the row it was read for: a fresh read of the list closes the panel. Opening it reads again.
  useEffect(() => { latest.current += 1; setOpen(false); setAnswer(null); setFailure(""); setBusy(false); }, [doc]);
  // Only a kept copy can be opened, so only a kept copy has anyone to list.
  if (doc?.signed_copy_status !== "kept") return null;
  if (failure === "signedOut") return <SignInAgain testid={`signed-copy-footing-${doc.id}`} />;

  const read = async () => {
    const mine = ++latest.current;
    setBusy(true);
    setFailure("");
    setAnswer(null);                         // never the last answer beside "Reading…"
    try {
      const { data } = await api.get(`/document-signatures/requests/${doc.id}/trainer-grounds`);
      if (mine === latest.current) setAnswer(data);
    } catch (error) {
      if (mine === latest.current) {
        setAnswer(null);
        setFailure(readFailure(error));
      }
    } finally {
      if (mine === latest.current) setBusy(false);
    }
  };
  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next) read();
  };
  const panelId = `signed-copy-footing-panel-${doc.id}`;

  return (
    <div className="mt-2" data-testid={`signed-copy-footing-${doc.id}`}>
      <button type="button" className="text-[12.5px] underline text-equine-ink min-h-11" onClick={toggle}
        aria-expanded={open} aria-controls={panelId}>
        {TITLE}
      </button>
      {open && (
        <div id={panelId} className="mt-1 space-y-3 text-[12.5px] text-equine-ink">
          {busy && <div role="status" className="text-equine-inkMuted">Reading…</div>}
          {failure && <div role="alert" className="text-equine-clay">{failure === "refused" ? NOT_AVAILABLE : CANNOT_READ}</div>}
          {answer && answer.applies === false && <div>{DOES_NOT_APPLY[answer.why] || DOES_NOT_APPLY.not_kept}</div>}
          {answer && answer.applies && answer.trainers.length === 0 && <div>{NOBODY}</div>}
          {answer && answer.applies && answer.trainers.map((trainer, t) => (
            <section key={`${trainer.name}-${t}`} aria-label={personWords(trainer)}>
              <h4 className="font-medium">{personWords(trainer)}</h4>
              <ul className="mt-1 space-y-2">
                {trainer.grounds.map((ground, g) => {
                  const [what, made] = groundWords(ground);
                  return (
                    <li key={`${ground.kind}-${g}`} className="border-l-2 border-equine-hairline pl-2">
                      <div className="font-medium">{what}</div>
                      <div>{made}</div>
                      {(ground.changed || []).map((change, c) => {
                        const words = changeWords(change);
                        return words ? <div key={`${change.kind}-${c}`}>{words}</div> : null;
                      })}
                      <div>{tieWords(ground.tie)}</div>
                      {ground.tie?.kind === "rider_record" && <div>{ground.tie.link_change
                        ? `Profile linked by ${ground.tie.link_change.by || NO_NAME}${onDate(ground.tie.link_change.at)}.`
                        : "Profile link maker and time: not recorded."}</div>}
                    </li>
                  );
                })}
              </ul>
              {(trainer.more || []).map((kind) => (
                <div key={kind} className="mt-1 text-equine-inkMuted">
                  {`More ${KIND_WORD[kind] || "records"} are on record than the ${answer.limit} shown.`}
                </div>
              ))}
            </section>
          ))}
          {answer && Array.isArray(answer.opened) && (
            <section aria-label={OPENED_TITLE}>
              <h4 className="font-medium">{OPENED_TITLE}</h4>
              {answer.opened.length === 0 && <div>{OPENED_NOBODY}</div>}
              <ul className="mt-1 space-y-2">
                {answer.opened.map((entry, o) => (
                  <li key={`${entry.at}-${o}`} className="border-l-2 border-equine-hairline pl-2">
                    {`${openedWords(entry)} ${footingWords(entry.footing)}`}
                    {entry.earlier_copy && (
                      <div>{`${EARLIER_COPY}${entry.earlier_copy.kept_at ? `, kept on ${fmtDate(entry.earlier_copy.kept_at)}` : ""}.`}</div>
                    )}
                    {entry.holds === false && <div className="font-medium">{NO_LONGER_HOLDS}</div>}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
    </div>
  );
}
