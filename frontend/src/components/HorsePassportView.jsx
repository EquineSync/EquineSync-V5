import React, { useEffect, useState } from "react";
import { api, fmtDate } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

// FF-06-R004: the horse's passport as one read projection, for a stated
// purpose. Every field says known or unknown, where it came from, when it was
// set, and whether it is disputed. Read only; hidden when the passport read is
// off for this environment or the viewer may not read it.

const LABELS = {
  name: "Name", breed: "Breed", color: "Color", age: "Age", height_hands: "Height (hands)",
  microchip_number: "Microchip", tattoo_number: "Tattoo", registry_numbers: "Registry numbers",
  date_of_birth: "Date of birth", sex: "Sex",
};
const SOURCE_LABEL = { correction: "Corrected", passport: "From the passport record", profile: "Profile" };
const LIFE_LABEL = { alive: "Alive", retired: "Retired", missing: "Missing", deceased: "Deceased", unknown: "Not recorded" };
const show = (value) => (Array.isArray(value) ? value.join(", ") : typeof value === "object" ? JSON.stringify(value) : String(value));

export default function HorsePassportView({ horseId, purpose = "owner_view" }) {
  const [data, setData] = useState(null);
  useEffect(() => {
    let active = true;
    setData(null);
    api.get(`/horses/${horseId}/passport`, { params: { purpose } })
      .then((r) => { if (active) setData(r.data); })
      .catch(() => { if (active) setData(null); });
    return () => { active = false; };
  }, [horseId, purpose]);
  if (!data?.fields || typeof data.fields !== "object" || Array.isArray(data.fields)) return null;
  const fields = Object.entries(data.fields);
  return (
    <Card hover={false} data-testid="horse-passport-view">
      <div className="flex items-baseline justify-between gap-2 mb-2">
        <div className="label-eyebrow">Passport</div>
        <div className="text-[11.5px] text-equine-platinum/60" data-testid="horse-passport-generated">As of {fmtDate(data.generated_at)}</div>
      </div>
      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-2 text-[13px]">
        {fields.map(([key, f]) => (
          <div key={key} data-testid={`horse-passport-field-${key}`}>
            <dt className="text-equine-platinum/60 text-[11.5px]">{LABELS[key] || key}</dt>
            <dd className="text-equine-ivory break-words">
              {f.state === "known" ? show(f.value) : "Unknown"}
              {f.disputed && <> <StatusPill tone="warning">Disputed</StatusPill></>}
            </dd>
            {f.state === "known" && (
              <div className="text-[11px] text-equine-platinum/50">
                {SOURCE_LABEL[f.source] || "Recorded"}{f.as_of ? ` ${fmtDate(f.as_of)}` : " (date not recorded)"}
              </div>
            )}
            {f.disputed && f.disputed_reason && <div className="text-[11px] text-equine-platinum/60" data-testid={`horse-passport-dispute-${key}`}>{f.disputed_reason}</div>}
          </div>
        ))}
      </dl>
      {"passport_recorded" in data && <div className="mt-3 text-[12.5px] text-equine-platinum/70" data-testid="horse-passport-record">
        {data.passport_recorded
          ? `Passport ${data.passport_record?.passport_number || "recorded"}${data.passport_record?.issued_by ? `, issued by ${data.passport_record.issued_by}` : ""}${data.passport_record?.updated_at ? ` (updated ${fmtDate(data.passport_record.updated_at)})` : ""}.`
          : "No passport record yet."}
      </div>}
      {data.life?.available && (
        <div className="mt-1 text-[12.5px] text-equine-platinum/70" data-testid="horse-passport-life">
          Life status: {LIFE_LABEL[data.life.life_status] || data.life.life_status}{data.life.meaning ? `. ${data.life.meaning}` : ""}
        </div>
      )}
      <div className="mt-2 text-[11.5px] text-equine-platinum/50" data-testid="horse-passport-notice">{data.notice}</div>
    </Card>
  );
}
