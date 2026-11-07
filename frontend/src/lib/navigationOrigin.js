import React from "react";
import { useInRouterContext, useLocation, useNavigationType } from "react-router-dom";
import { featureHomeForPath } from "./featureHomes";
import { safeLoginReturnPath } from "./loginReturn";

// FF-01-R002: Back returns to the in-app page this one was opened from, else
// the feature's home; never to an outside page or one this user cannot open.
// Origins live only in memory, keyed by React Router's history key, so the
// browser's own back and forward keep each entry's origin. A reload or a barn
// switch (a full page load) clears them; so do signing out and any change of
// signed-in user, role or barn. Each origin also records how many history
// entries back it is, so Back returns through history (the same address and
// link state; the page reloads its data) instead of adding an entry. Two
// navigations in one handler are counted as one step (rare, stays in the app).
const MAX_ORIGINS = 200;
const origins = new Map();
let last = null;
let lastIdentity;

const pathOnly = (path) => String(path || "").split(/[?#]/)[0].replace(/\/$/, "") || "/";

// `identity` is the signed-in user, role and barn, null when signed out, and
// undefined while the session is being read (the app re-reads it on every
// browser back/forward): an unknown identity changes nothing, any other change
// (signing out included) clears the origins.
export const recordNavigation = ({ key, path, type, identity, state }) => {
  if (identity !== undefined && identity !== lastIdentity) {
    origins.clear();
    last = null;
    lastIdentity = identity;
  }
  if (last && last.key !== key) {
    const before = origins.get(last.key);
    if (type === "PUSH" && pathOnly(last.path) === pathOnly(path)) {
      // Same page, new query (a tab or filter): keep where the page came from.
      if (before) origins.set(key, { from: before.from, steps: before.steps + 1 });
    } else if (type === "PUSH" && !state?.appBack) {
      origins.set(key, { from: last.path, steps: 1 });
    } else if (type === "REPLACE" && before) {
      origins.set(key, before);
    }
    while (origins.size > MAX_ORIGINS) origins.delete(origins.keys().next().value);
  }
  last = { key, path };
};

// The identity the tracker is given: unknown while the session is read. A user
// with no barn on their record belongs to the primary barn, as the server says,
// so a record read with and without it is one identity, not a change.
const PRIMARY_BARN_ID = "primary";
export const originIdentity = ({ user, loading, barnId }) => (loading ? undefined
  : user?.id ? `${user.id}:${user.role || ""}:${barnId || user.barn_id || PRIMARY_BARN_ID}` : null);

export const originFor = (key) => origins.get(key) || null;

export const resetNavigationOrigins = () => {
  origins.clear();
  last = null;
  lastIdentity = undefined;
};

// A return target is a local application page (the sign-in return rules) that
// maps to a mounted feature, and is not the page itself.
export const safeReturnTarget = (candidate, currentPath) => {
  const safe = safeLoginReturnPath(candidate);
  if (!safe || !featureHomeForPath(pathOnly(safe))) return null;
  return pathOnly(safe) === pathOnly(currentPath) ? null : safe;
};

// { to, origin, steps }: `steps` is set when the target is that many history
// entries back, so Back can go there through history.
export const returnTargetFor = ({ pathname, search = "", state, key }) => {
  const here = `${pathname}${search}`;
  const recorded = originFor(key);
  const recordedTarget = recorded && safeReturnTarget(recorded.from, here);
  const explicit = safeReturnTarget(state?.from, here);
  if (explicit) return { to: explicit, origin: true, steps: explicit === recordedTarget ? recorded.steps : null };
  if (recordedTarget) return { to: recordedTarget, origin: true, steps: recorded.steps };
  const home = featureHomeForPath(pathname);
  return home && home !== pathOnly(pathname) ? { to: home, origin: false, steps: null } : null;
};

function RoutedTracker({ identity }) {
  const location = useLocation();
  const type = useNavigationType();
  // Recorded while rendering, not in an effect: the tracker renders before the
  // routes, so the page opened by this navigation already sees its origin.
  // Recording is idempotent per history key (a second render changes nothing).
  recordNavigation({ key: location.key, path: `${location.pathname}${location.search}${location.hash}`,
                     type, identity, state: location.state });
  return null;
}

// Mount once, before <Routes>, inside the router and the auth provider.
export function NavigationOriginTracker({ identity }) {
  return useInRouterContext() ? <RoutedTracker identity={identity} /> : null;
}

export function useReturnTarget() {
  const location = useLocation();
  return returnTargetFor(location);
}
