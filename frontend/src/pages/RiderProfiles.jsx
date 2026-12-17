import React, { useCallback } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { Card, PageHeader } from "../components/Primitives";
import RiderEvidenceRead from "../components/RiderEvidenceRead";
import { isRecord, isRow, isText, isTextList } from "../hooks/useWidgetRead";
import RiderProgramEditor from "../components/RiderProgramEditor";
import RiderProgramProgress from "../components/RiderProgramProgress";
import RiderHistory from "../components/RiderHistory";
import SignInAgain from "../components/SignInAgain";
import { useAuth } from "../context/AuthContext";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { platformDashboardFirst } from "../lib/roleLanding";
import { activeBarn } from "../lib/api";
import { barnDate, barnTime } from "../lib/barnTime";
import { PROFILE_READERS, canBrowseRiderDirectory, riderProfilePath } from "../lib/riderProfiles";

const capability = data => typeof data?.available === "boolean" ? data : null;
const directory = data => Array.isArray(data) && data.every(row => isRow(row) && isText(row.full_name))
  ? data.map(({ id, full_name }) => ({ id, full_name })) : null;
const relationships = { staff: "Barn staff", guardian: "Guardian", self: "Your own profile", account_holder: "Linked account holder" };
const ages = { adult: "Adult", minor_13_to_17: "Age 13–17", under_13: "Under 13" };
const words = value => String(value).toLowerCase().replaceAll("_", " ");

const isCount = value => Number.isInteger(value) && value >= 0;
function isProfile(data, riderId) {
  if (!isRecord(data) || data.rider?.id !== riderId || !Object.prototype.hasOwnProperty.call(relationships, data.relationship)) return false;
  const { rider, lessons, trainer, horses, guardians, practice } = data;
  return isText(rider.full_name) && isText(rider.birthdate) && isText(rider.age_band) &&
    (!trainer || isText(trainer.name)) && isText(data.barn_timezone) && isText(data.horses_note) &&
    isRecord(lessons) && [lessons.recent, lessons.recent_days, lessons.upcoming].every(isCount) && isText(lessons.next_start_time) &&
    Array.isArray(horses) && horses.every(horse => isRow(horse) && isText(horse.name) && isCount(horse.lessons)) &&
    (practice == null || isCount(practice.active_items)) &&
    (guardians == null || (Array.isArray(guardians) && guardians.every(person => isRecord(person) &&
      isText(person.name) && isText(person.consent) && isTextList(person.scopes))));
}

function ProfileContext({ data }) {
  const { rider, lessons, horses, practice, guardians, relationship, barn_timezone: zone } = data;
  const next = lessons.next_start_time;
  const age = Object.prototype.hasOwnProperty.call(ages, rider.age_band) ? ages[rider.age_band] : null;
  const birthdate = relationship === "staff" ? rider.birthdate : null;
  return <>
    <PageHeader title={rider.full_name || "Rider profile"} />
    <Card className="mb-5">
      <h2 className="font-display text-2xl">Rider context</h2>
      <p>{relationships[relationship]}</p>
      {(age || !birthdate) && <p>{age || "Age band not known"}</p>}
      {birthdate && <p>Date of birth · {birthdate}</p>}
      <p>Trainer · {data.trainer?.name || "No trainer named"}</p>
      <p>{lessons.recent} {lessons.recent === 1 ? "lesson" : "lessons"} in the last {lessons.recent_days} days · {lessons.upcoming} upcoming</p>
      {next && <p>Next lesson · {barnDate(next, zone) ? barnTime(next, zone) : "Barn time unavailable"}</p>}
      {lessons.truncated && <p>Lesson counts and horses reflect a limited set of records.</p>}
      {practice && <p>Active practice items · {practice.active_items}</p>}
      {relationship === "staff" && Array.isArray(guardians) && <section className="mt-4">
        <h3 className="font-semibold">Guardians</h3>
        {guardians.length ? <ul>{guardians.map((person, index) => <li key={index}>
          <span>{person.name || "Guardian"}</span> · Consent {words(person.consent || "unknown")}
          {person.scopes?.length > 0 && <span> · {person.scopes.map(words).join(", ")}</span>}
        </li>)}</ul> : <p>No current guardians listed.</p>}
      </section>}
    </Card>
    <Card className="mb-5">
      <h2 className="font-display text-2xl">Horses on lessons</h2>
      {data.horses_note && <p className="text-equine-inkMuted">{data.horses_note}</p>}
      {horses.length ? <ul>{horses.map(horse => <li key={horse.id}>{horse.name || "Unnamed horse"} · {horse.lessons} {horse.lessons === 1 ? "lesson" : "lessons"}</li>)}</ul>
        : <p>No horses recorded on these lessons.</p>}
    </Card>
  </>;
}

function Workspace({ riderId, directoryAllowed }) {
  const [query] = useSearchParams();
  const { locked, lock, requestConfig } = useOperationalContext();
  const pick = useCallback(data => isProfile(data, riderId) ? data : null, [riderId]);
  const read = { config: requestConfig, onExpiry: lock };
  if (locked) return <SignInAgain testid="rider-profiles" />;
  if (!riderId) {
    if (!directoryAllowed) return <p role="status">The rider directory is unavailable.</p>;
    return <main key="directory"><PageHeader title="Rider profiles" />
      <RiderEvidenceRead {...read} path="/practice/available" pick={capability} label="Rider directory">{answer => {
        if (!answer.available) return <p role="status">Rider profiles are unavailable.</p>;
        if (answer.rider_programs === true && query.get("view") === "programs") return <>
          <Link className="underline" to="/rider-profiles">Back to rider directory</Link>
          <RiderProgramEditor read={read} />
        </>;
        return <>
          {answer.rider_programs === true && <Link className="underline" to="/rider-profiles?view=programs">Manage rider programs</Link>}
          <RiderEvidenceRead {...read} path="/riders" pick={directory} label="Rider directory">{riders => riders.length ?
            <Card><ul>{riders.map(row => <li key={row.id}><Link className="underline" to={riderProfilePath(row.id)}>{row.full_name || "Unnamed rider"}</Link></li>)}</ul></Card>
            : <p role="status">No riders are listed in this barn.</p>}</RiderEvidenceRead>
        </>;
      }}</RiderEvidenceRead>
    </main>;
  }
  const base = `/riders/${encodeURIComponent(riderId)}`;
  return <main key={base} className="max-w-5xl mx-auto space-y-3">
    {directoryAllowed ? <Link className="underline" to="/rider-profiles">Rider profiles</Link>
      : <Link className="underline" to="/my-lessons">My lessons</Link>}
    <RiderEvidenceRead {...read} path={base + "/profile"} pick={pick} label="Rider profile">{data => <>
      <ProfileContext data={data} />
      {data.rider_program && <RiderProgramProgress initial={data.rider_program} zone={data.barn_timezone} base={base + "/program"} read={read} />}
      <RiderHistory riderId={riderId} base={base} staff={data.relationship === "staff"} {...read} />
    </>}</RiderEvidenceRead>
  </main>;
}

export default function RiderProfiles() {
  const { riderId } = useParams();
  const { user } = useAuth();
  if (!PROFILE_READERS.includes(user?.role) || platformDashboardFirst(user)) return <p role="status">Rider profiles are unavailable.</p>;
  const identity = [user.id, activeBarn?.get?.() || user.barn_id || user.primary_barn_id, user.role, user.platform_role, user.minor_status];
  return <Workspace key={JSON.stringify(identity)} riderId={riderId} directoryAllowed={canBrowseRiderDirectory(user)} />;
}
