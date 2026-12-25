// FF-06-R003 (Q8): a history entry opens where its page shows that record to this reader, and nowhere else.
import { ownerRecordLink, staffRecordLink } from "./historyRecordLinks";

const vet = { id: "v", category: "vet", event_type: "task.completed" };
const meds = { id: "m", category: "medication", event_type: "task.completed" };
const feed = { id: "f", category: "feed", event_type: "task.skipped" };
const turnout = { id: "t", category: "turnout_out", event_type: "task.completed" };
const life = { id: "identity-hlf", category: "identity", event_type: "life_fact.birth" };
const kind = (event_type) => ({ id: `identity-${event_type}`, category: "identity", event_type });

test("the horse page opens a task entry on its kind's tab, and any other task opens nothing", () => {
  const at = { horseId: "h 1", lifeShown: true, manages: true };
  expect(staffRecordLink(vet, at)).toBe("/horses/h%201?tab=health");
  expect(staffRecordLink(meds, at)).toBe("/horses/h%201?tab=medications");
  expect(staffRecordLink(feed, at)).toBe("/horses/h%201?tab=feed");
  for (const ev of [turnout, { category: "custom" }, { category: "farrier" }, {}, null]) expect(staffRecordLink(ev, at)).toBeNull();
  expect(staffRecordLink(vet, { lifeShown: true, manages: true })).toBeNull();
});

test("the horse page opens a life event only while its panel shows", () => {
  expect(staffRecordLink(life, { horseId: "h-1", lifeShown: true })).toBe("/horses/h-1?tab=timeline#life-events");
  expect(staffRecordLink(life, { horseId: "h-1", lifeShown: false, manages: true })).toBeNull();
});

test("the horse page opens identity, passport, merge and transfer entries on the Identity tab for management only", () => {
  for (const type of ["horse.correction_applied", "horse.correction_recorded", "horse.identity_request_declined",
    "horse.identity_request_withdrawn", "horse.passport_recorded", "horse.merge_applied", "horse.merge_records_moved",
    "horse.transfer_completed"]) {
    expect(staffRecordLink(kind(type), { horseId: "h-1", manages: true })).toBe("/horses/h-1?tab=identity");
    expect(staffRecordLink(kind(type), { horseId: "h-1", manages: false, lifeShown: true })).toBeNull();
  }
  expect(staffRecordLink(kind("horse.something_new"), { horseId: "h-1", manages: true })).toBeNull();
});

test("the owner page opens a vet entry on the Health section's records only while it shows some", () => {
  const here = "/owner/horses/Juniper";
  expect(ownerRecordLink(vet, { here, vetShown: true })).toBe("/owner/horses/Juniper#care-health");
  expect(ownerRecordLink(vet, { here, vetShown: false, lifeShown: true, passportShown: true })).toBeNull();
  for (const ev of [meds, feed, turnout]) expect(ownerRecordLink(ev, { here, vetShown: true, lifeShown: true, passportShown: true })).toBeNull();
  expect(ownerRecordLink(vet, { vetShown: true })).toBeNull();
});

test("the owner page opens a life event on its panel, and identity and passport entries on the passport, while shown", () => {
  const here = "/owner/horses/Juniper?x=1";
  expect(ownerRecordLink(life, { here, lifeShown: true })).toBe("/owner/horses/Juniper?x=1#life-events");
  expect(ownerRecordLink(life, { here, lifeShown: false, passportShown: true })).toBeNull();
  for (const type of ["horse.correction_applied", "horse.identity_request_declined", "horse.passport_recorded"]) {
    expect(ownerRecordLink(kind(type), { here, passportShown: true })).toBe("/owner/horses/Juniper?x=1#passport");
    expect(ownerRecordLink(kind(type), { here, passportShown: false, lifeShown: true })).toBeNull();
  }
  for (const type of ["horse.merge_applied", "horse.merge_records_moved", "horse.transfer_completed"])
    expect(ownerRecordLink(kind(type), { here, passportShown: true, lifeShown: true, vetShown: true })).toBeNull();
});
