const shortLabel = /^[\p{L}][\p{L}\p{M}'’-]*(?: [\p{L}][\p{M}]*\.)?$/u;
export const isGroupLabel = label => typeof label === "string" && shortLabel.test(label);

const namePart = /^[\p{L}][\p{L}\p{M}'’-]*$/u;
const middleInitial = /^\p{L}\.$/u;
const nameSuffix = /^(?:jr|sr|ii|iii|iv|v)\.?$/i;

export function groupName(value, fallback = "Rider") {
  if (typeof value !== "string") return fallback;
  const normalized = value.normalize("NFC").trim();
  if (isGroupLabel(normalized)) return normalized;
  const parts = normalized.split(/\s+/);
  if (parts.length > 2 && nameSuffix.test(parts[parts.length - 1])) parts.pop();
  if (!parts.every((part, index) => namePart.test(part)
      || (index > 0 && index < parts.length - 1 && middleInitial.test(part)))) return fallback;
  if (parts.length === 1) return parts[0];
  const lastInitial = Array.from(parts[parts.length - 1])[0].toUpperCase();
  return `${parts[0]} ${Array.from(lastInitial)[0]}.`;
}

// Search only the directory already visible to this user. Keep option labels abbreviated.
export function groupChoices(people, query, fallback) {
  const term = query.trim();
  const search = term.toLowerCase();
  const exact = term && people.find(person => person.id === term);
  const matches = exact ? [exact] : people.filter(person => !search
    || (typeof person.full_name === "string" && person.full_name.toLowerCase().includes(search)));
  const choices = matches.map(person => ({ id: person.id, label: groupName(person.full_name, fallback) }));
  const counts = new Map();
  for (const { label } of choices) counts.set(label, (counts.get(label) || 0) + 1);
  return choices.map(choice => ({ ...choice, ambiguous: counts.get(choice.label) > 1 }));
}
