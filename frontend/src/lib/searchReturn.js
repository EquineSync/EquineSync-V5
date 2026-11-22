// FF-01-R004 (FF-01-AC004): the global search query kept for the return from an opened result.
//
// It lives outside the app shell because every Back re-confirms the session: AuthContext clears the person on
// popstate and the shell unmounts until /auth/me answers. It is memory only (never storage) and belongs to one
// person, home barn and active barn. It is handed back only for the exact history entry it was kept for, and
// only once the confirmed session is still that person in that barn (A2).
import { activeBarn, sessionIdentity, tokens } from "./api";

let kept = null;

const homeBarnOf = (user) => user?.barn_id || user?.primary_barn_id || null;
const read = () => ({
  token: tokens.getAccess(),
  barn: activeBarn.get(),
  identity: sessionIdentity.get(),
  credentials: sessionIdentity.credentialsCurrent(),
});

export const forgetSearchForReturn = () => { kept = null; };

// A page leaving (or entering the back/forward cache) takes the query with it.
if (typeof window !== "undefined") window.addEventListener("pagehide", forgetSearchForReturn);

export const keepSearchForReturn = ({ entryKey, query, user }) => {
  try {
    const now = read();
    kept = user?.id && entryKey && query && now.token
      ? { entryKey, query, userId: user.id, homeBarn: homeBarnOf(user), activeBarn: now.barn }
      : null;
  } catch { kept = null; }
};

// Called on every authority signal while the shell is up. A re-confirmation in progress (no confirmed
// identity yet) is not a change; a cleared session, another barn or another person is, and drops the query.
export const recheckSearchForReturn = () => {
  if (!kept) return;
  try {
    const now = read();
    if (!now.token || now.barn !== kept.activeBarn || (now.identity && now.identity.userId !== kept.userId)) kept = null;
  } catch { kept = null; }
};

// The query for this history entry, if the confirmed session is still the person and barn it was typed under.
// Taking it consumes it either way.
export const takeSearchForReturn = ({ entryKey, user }) => {
  if (!kept || kept.entryKey !== entryKey) return null;
  const held = kept;
  kept = null;
  try {
    const now = read();
    const samePerson = user?.id === held.userId && now.identity?.userId === held.userId && now.credentials && Boolean(now.token);
    const sameBarn = homeBarnOf(user) === held.homeBarn && now.barn === held.activeBarn;
    return samePerson && sameBarn ? held.query : null;
  } catch { return null; }
};
