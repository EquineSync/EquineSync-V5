// The same durable reference appears in the profile-link chooser and in Guardian authority.
export const profileLabel = profile => {
  const name = [profile.display_name, profile.name, profile.full_name]
    .find(value => typeof value === "string" && value.trim());
  return `${name?.trim() || "Name not recorded"} · Student reference ${profile.id}`;
};
