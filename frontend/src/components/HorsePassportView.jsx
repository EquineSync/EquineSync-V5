import React, { useEffect, useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

// FF-06-R004: the horse's passport as one read projection, for a stated
// purpose. Every field says known or unknown, where it came from, when it was
// set, and whether it is disputed. Read only; hidden when the passport read is
// off for this environment or the viewer may not read it (both answer 404).
// FF-06-R009: a read that failed says so and can be tried again, so a failure
// never reads as "no passport". onShown(bool) tells the page whether there is
// a passport section on screen, so a link to it is never offered for nothing.
// A change of `reread` reads again in place: the passport on screen stays until
// the new answer, so the section, its link and a #passport landing hold. A new
// horse, purpose or Try again starts empty.
const REFUSED = new Set([403, 404, 422]);

const LABELS = {
  name: "Name", breed: "Breed", color: "Color", age: "Age", height_hands: "Height (hands)",
  microchip_number: "Microchip", tattoo_number: "Tattoo", registry_numbers: "Registry numbers",
  date_of_birth: "Date of birth", sex: "Sex",
};
const SOURCE_LABEL = { correction: "Corrected", passport: "From the passport record", profile: "Profile" };
const LIFE_LABEL = { alive: "Alive", retired: "Retired", missing: "Missing", deceased: "Deceased", unknown: "Not recorded" };
const usable = (data) => Boolean(data?.fields && typeof data.fields === "object" && !Array.isArray(data.fields));
const show = (value) => (Array.isArray(value) ? value.join(", ") : typeof value === "object" ? JSON.stringify(value) : String(value));

export default function HorsePassportView({ horseId, purpose = "owner_view", onShown, reread = 0 }) {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const shown = useRef(onShown);
  shown.current = onShown;
  const readFor = useRef(null);
  useEffect(() => {
    let active = true;
    const subject = `${horseId}\n${purpose}\n${attempt}`;
    if (readFor.current !== subject) {
      readFor.current = subject;
      setData(null);
      setFailed(false);
      shown.current?.(false);   // nothing is on screen until this read answers
    }
    api.get(`/horses/${horseId}/passport`, { params: { purpose } })
      .then((r) => {
        if (!active) return;
        setData(r.data);
        setFailed(false);   // a re-read in place may follow a failed read
        shown.current?.(usable(r.data));
      })
      .catch((err) => {
        if (!active) return;
        setData(null);
        const refused = REFUSED.has(err?.response?.status);
        setFailed(!refused);
        shown.current?.(!refused);
      });
    return () => { active = false; };
  }, [horseId, purpose, attempt, reread]);
  if (failed) return (
    <Card hover={false} data-testid="horse-passport-failed">
      <div className="label-eyebrow mb-2">Passport</div>
      <div role="alert" className="text-sm text-equine-inkMuted flex items-center gap-3 flex-wrap">
        The passport could not be loaded.
        <button type="button" className="btn-secondary min-h-[44px]" onClick={() => setAttempt((n) => n + 1)}
          data-testid="horse-passport-retry">Try again</button>
      </div>
    </Card>
  );
  if (!usable(data)) return null;
  const fields = Object.entries(data.fields);
  return (
    <Card hover={false} data-testid="horse-passport-view">
      <div className="flex items-baseline justify-between gap-2 mb-2">
        <div className="label-eyebrow">Passport</div>
        <div className="text-sm text-equine-inkMuted" data-testid="horse-passport-generated">As of {fmtDate(data.generated_at)}</div>
      </div>
      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-2 text-sm">
        {fields.map(([key, f]) => (
          <div key={key} data-testid={`horse-passport-field-${key}`}>
            <dt className="text-equine-inkMuted text-sm">{LABELS[key] || key}</dt>
            <dd className="text-equine-ivory break-words">
              {f.state === "known" ? show(f.value) : "Unknown"}
              {f.disputed && <> <StatusPill tone="warning">Disputed</StatusPill></>}
            </dd>
            {f.state === "known" && (
              <div className="text-sm text-equine-inkMuted">
                {SOURCE_LABEL[f.source] || "Recorded"}{f.as_of ? ` ${fmtDate(f.as_of)}` : " (date not recorded)"}
              </div>
            )}
            {f.disputed && f.disputed_reason && <div className="text-sm text-equine-inkMuted" data-testid={`horse-passport-dispute-${key}`}>{f.disputed_reason}</div>}
          </div>
        ))}
      </dl>
      {"passport_recorded" in data && <div className="mt-3 text-sm text-equine-inkMuted" data-testid="horse-passport-record">
        {data.passport_recorded
          ? `Passport ${data.passport_record?.passport_number || "recorded"}${data.passport_record?.issued_by ? `, issued by ${data.passport_record.issued_by}` : ""}${data.passport_record?.updated_at ? ` (updated ${fmtDate(data.passport_record.updated_at)})` : ""}.`
          : "No passport record yet."}
      </div>}
      {data.life?.available && (
        <div className="mt-1 text-sm text-equine-inkMuted" data-testid="horse-passport-life">
          Life status: {LIFE_LABEL[data.life.life_status] || data.life.life_status}{data.life.meaning ? `. ${data.life.meaning}` : ""}
        </div>
      )}
      <div className="mt-2 text-sm text-equine-inkMuted" data-testid="horse-passport-notice">{data.notice}</div>
    </Card>
  );
}
