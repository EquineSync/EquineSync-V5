const text = value => typeof value === "string" && value.trim() ? value : null;
const present = value => value !== null && value !== undefined && value !== "";
const quantity = (value, unit) => typeof value === "number" && Number.isFinite(value)
  ? `${value}${text(unit) ? ` ${unit}` : " (unit not recorded)"}`
  : text(value) && text(unit) ? `${value} ${unit}` : null;

// Only literal, known planned fields. These lines never populate payload_actual.
export function scheduledFeedLines(payload) {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return [];
  const lines = [];
  for (const [kind, label] of [["hay", "Hay"], ["grain", "Grain"]]) {
    const name = text(payload[`${kind}_type`]);
    const value = payload[`${kind}_lbs`];
    if (name || present(value)) {
      const amount = typeof value === "number" && Number.isFinite(value) ? `${value} lb` : present(value) ? "amount unavailable" : "amount not recorded";
      lines.push(`${label}: ${[name, amount].filter(Boolean).join(" · ")}`);
    }
  }
  if (text(payload.feed_type)) lines.push(payload.feed_type);
  if (present(payload.amount)) lines.push(quantity(payload.amount, payload.unit) || "Recorded amount unavailable");
  if (text(payload.supplements)) lines.push(payload.supplements);
  else if (Array.isArray(payload.supplements)) {
    const names = payload.supplements.filter(item => text(item));
    lines.push(...names);
    if (names.length !== payload.supplements.length) lines.push("Some supplement details are unavailable");
  } else if (present(payload.supplements)) lines.push("Supplement details are unavailable");
  if (text(payload.instructions)) lines.push(payload.instructions);
  return lines;
}

export function validCurrentFeed(data, horseId) {
  const nullableText = value => value == null || typeof value === "string";
  return data?.horse_id === horseId && nullableText(data.feed_plan) && Array.isArray(data.meals)
    && data.meals.every(meal => meal && typeof meal.feed_template_id === "string"
      && nullableText(meal.meal) && nullableText(meal.time) && nullableText(meal.ration)
      && nullableText(meal.instructions) && typeof meal.on_schedule === "boolean"
      && nullableText(meal.task_template_id));
}
