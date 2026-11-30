// Use the event's authorized order for ordinals, before filtering a control's choices.
export function distinguishLabels(choices, noun) {
  const counts = new Map();
  const seen = new Map();
  for (const { label } of choices) {
    const key = label.toLowerCase();
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return choices.map(choice => {
    const key = choice.label.toLowerCase();
    const total = counts.get(key);
    if (total === 1) return choice;
    const index = (seen.get(key) || 0) + 1;
    seen.set(key, index);
    const position = index + " of " + total;
    const label = noun === "rider" && key === "rider" ? "Rider " + position : choice.label + " (" + noun + " " + position + ")";
    return { ...choice, label };
  });
}

export const cleanName = name => typeof name === "string" ? name.trim().replace(/\s+/g, " ") : "";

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
