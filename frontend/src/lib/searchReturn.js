// FF-01-R004 (FF-01-AC004): the global search query kept for the return from an opened result.
//
// It lives outside the app shell because every Back re-confirms the session: AuthContext clears the person on
// popstate and the shell unmounts until /auth/me answers. It is memory only (never storage) and belongs to one
// person, home barn and active barn. While it is held it watches every authority signal itself, shell or no
// shell, and drops the query on a cleared session, another active barn or another person (A2). It is handed back
// once, only for the history entry it was kept for, only after that page was really left, and only once the
// confirmed session is still that person in that barn. After a Back that is a session confirmed since the Back.
import { activeBarn, sessionIdentity, subscribeAuthorityChanges, tokens } from "./api";

let kept = null;
let unsubscribe = null;

const homeBarnOf = (user) => user?.barn_id || user?.primary_barn_id || null;
const read = () => ({
  token: tokens.getAccess(),
  barn: activeBarn.get(),
  identity: sessionIdentity.get(),
  credentials: sessionIdentity.credentialsCurrent(),
});
const stopWatching = () => {
  const stop = unsubscribe;
  unsubscribe = null;
  try { stop?.(); } catch { /* an observer must never interrupt an identity barrier */ }
};

export const forgetSearchForReturn = () => { kept = null; stopWatching(); };

// A page leaving (or entering the back/forward cache) takes the query with it.
if (typeof window !== "undefined") window.addEventListener("pagehide", forgetSearchForReturn);

// #1727: a browser lets the route change before AuthContext hears the Back, so the shell is shown the returned
// entry under the session from before the Back, and is taken away a moment later for the re-confirmation. The
// Back is noted here ahead of the route change (capture), and the query then waits for a session confirmed since.
const noteBack = () => {
  if (!kept) return;
  try { kept.back = sessionIdentity.version(); } catch { forgetSearchForReturn(); }
};
if (typeof window !== "undefined") window.addEventListener("popstate", noteBack, true);
const awaitsBack = () => {
  if (kept.back === undefined) return false;
  try { return !sessionIdentity.get() || sessionIdentity.version() === kept.back; } catch { return false; }
};

// A re-confirmation in progress (no confirmed identity yet) is not a change; a cleared session, another active
// barn or another person is, and drops the query.
export const recheckSearchForReturn = () => {
  if (!kept) return;
  try {
    const now = read();
    const otherIdentity = now.identity && (now.identity.userId !== kept.userId || (now.identity.barnId || null) !== kept.homeBarn);
    if (!now.token || now.barn !== kept.activeBarn || otherIdentity) forgetSearchForReturn();
  } catch { forgetSearchForReturn(); }
};

export const keepSearchForReturn = ({ entryKey, query, user }) => {
  forgetSearchForReturn();
  try {
    const now = read();
    if (!user?.id || !entryKey || !query || !now.token) return;
    kept = { entryKey, query, userId: user.id, homeBarn: homeBarnOf(user), activeBarn: now.barn, left: false };
    if (typeof subscribeAuthorityChanges === "function") unsubscribe = subscribeAuthorityChanges(recheckSearchForReturn);
  } catch { forgetSearchForReturn(); }
};

// The shell reports each history entry it shows. Being anywhere else first is what makes the kept entry a return.
export const noteSearchLocation = (entryKey) => {
  if (kept && entryKey !== kept.entryKey) kept.left = true;
};

// The query for this history entry, if this is a return to it and the confirmed session is still the person
// and barn it was typed under. Taking it consumes it either way, except while it waits for the session after a Back.
export const takeSearchForReturn = ({ entryKey, user }) => {
  if (!kept || kept.entryKey !== entryKey || !kept.left) return null;
  if (awaitsBack()) return null;
  const held = kept;
  forgetSearchForReturn();
  try {
    const now = read();
    const samePerson = user?.id === held.userId && now.identity?.userId === held.userId && now.credentials && Boolean(now.token);
    const sameBarn = homeBarnOf(user) === held.homeBarn && now.barn === held.activeBarn;
    return samePerson && sameBarn ? held.query : null;
  } catch { return null; }
};
