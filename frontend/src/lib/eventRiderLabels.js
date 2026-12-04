export const cleanName = name => typeof name === "string" ? name.trim().replace(/\s+/g, " ") : "";
const labelKey = label => cleanName(label).toLowerCase();

// Reserve even the last literal in the authorized order before naming the first duplicate.
export function distinguishLabels(choices, noun, keyOf = labelKey) {
  const counts = new Map();
  const seen = new Map();
  for (const { label } of choices) {
    const key = keyOf(label);
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  const reserved = new Set(counts.keys());
  return choices.map(choice => {
    const key = keyOf(choice.label);
    const total = counts.get(key);
    if (total === 1) return choice;
    const index = (seen.get(key) || 0) + 1;
    seen.set(key, index);
    const position = index + " of " + total;
    const ordinal = noun === "rider" && key === "rider" ? "Rider " + position : choice.label + " (" + noun + " " + position + ")";
    const preferred = choice.context ? choice.label + " · " + choice.context : ordinal;
    let label = preferred;
    for (let suffix = 2; reserved.has(keyOf(label)); suffix += 1) {
      label = preferred + " (" + suffix + ")";
    }
    reserved.add(keyOf(label));
    return { ...choice, label };
  });
}

const renderedKey = label => labelKey(label.normalize("NFC"));

export function allocationRiderLabels(rows) {
  const choices = rows.map(({ rider_name, rider_id }) => ({
    label: cleanName(rider_name) ? rider_name : "Rider", context: rider_id,
  }));
  return new Map(distinguishLabels(choices, "rider", renderedKey).map(row => [row.context, row.label]));
}

export function allocationReceiptLabels(rows) {
  const choices = rows.map(({ id, allocation_id, label, version }) => {
    const name = cleanName(label) ? label : "Shared allocation";
    const title = name + " · Approved v" + version;
    return { name, title, label: title, context: id || allocation_id };
  });
  return new Map(distinguishLabels(choices, "split", renderedKey).map(row => [
    row.context, { name: row.name, label: row.label, suffix: row.label.slice(row.title.length) },
  ]));
}

export function eventRiders(entries = []) {
  const people = new Map();
  for (const entry of entries) {
    const id = entry.rider_id;
    const placed = entry.state === "entered" || entry.state === "waitlisted";
    const person = people.get(id);
    if (person) {
      person.placed ||= placed;
      person.name ||= cleanName(entry.rider_name);
    } else {
      people.set(id, { id, name: cleanName(entry.rider_name), placed });
    }
  }
  const choices = Array.from(people.values(), person => ({ ...person, label: person.name || "Rider" }));
  return new Map(distinguishLabels(choices, "rider").map(person => [person.id, person]));
}
