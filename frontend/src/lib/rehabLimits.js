// FF-10-R007 slice 2 (CARE_REHAB_LIMITS_ENABLED): the limits a rehab or turnout task shows, read when the task is
// read, and what a worker records against them. Where the lane is off a task carries no current_limits and
// nothing here changes how a step is logged.
import { restrictionText } from "../components/CareWatch";

export const REASON_TEXT = {
  minutes_over_task_limit: "More minutes than the step allows",
  minutes_over_stall_rest_limit: "More minutes than stall rest allows",
  surface_differs: "A different surface from the one set",
  limits_changed_since_shown: "The limits changed after they were shown",
};

export const reasonText = (reason) => REASON_TEXT[reason] || "Over its limits";

/** One line per limit in force: the task's own, then each stall-rest order on its horses. */
export const limitLines = (current, horses = {}) => {
  if (!current) return [];
  const lines = [];
  const own = current.task;
  if (own) {
    const parts = [own.activity, own.minutes && `up to ${own.minutes} min`, own.surface && `on ${own.surface}`]
      .filter(Boolean).join(" · ");
    lines.push({ key: "task", text: `Step limits: ${parts || "set"}`, notes: own.notes || "" });
  }
  (current.stall_rest || []).forEach((order) => {
    const name = horses[order.horse_id]?.name;
    lines.push({ key: order.order_id,
      text: `Stall rest${name ? ` (${name})` : ""}: ${restrictionText(order.restrictions)} · version ${order.version}`,
      notes: "" });   // restrictionText already carries the order's notes
  });
  return lines;
};

/** The version the worker was shown: one number for a single order, else {order_id: version}. */
export const shownVersion = (current) => {
  const orders = current?.stall_rest || [];
  if (orders.length === 0) return null;
  if (orders.length === 1) return orders[0].version;
  return Object.fromEntries(orders.map((o) => [o.order_id, o.version]));
};

/** What a completion carries: the observation, and the version shown. Empty fields are left out. */
export const observationPayload = (current, { minutes, surface, notes }) => {
  const observed = {};
  const mins = String(minutes ?? "").trim();
  if (mins !== "" && Number.isFinite(Number(mins))) observed.minutes = Number(mins);
  if (String(surface || "").trim()) observed.surface = String(surface).trim();
  if (String(notes || "").trim()) observed.notes = String(notes).trim();
  const out = { observed };
  const version = shownVersion(current);
  if (version !== null) out.limits_version = version;
  return out;
};
