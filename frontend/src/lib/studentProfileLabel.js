// The same durable reference appears in the profile-link chooser and in Guardian authority.
export const profileLabel = profile =>
  `${String(profile.display_name || profile.name || profile.full_name || "").trim() || "Name not recorded"} · Student reference ${profile.id}`;
