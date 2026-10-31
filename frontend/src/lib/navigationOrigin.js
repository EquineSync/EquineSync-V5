import React from "react";
import { useInRouterContext, useLocation, useNavigationType } from "react-router-dom";
import { featureHomeForPath } from "./featureHomes";
import { safeLoginReturnPath } from "./loginReturn";

// FF-01-R002: Back returns to the in-app page this one was opened from, else
// the feature's home; never to an outside page or one this user cannot open.
// Origins live only in memory, keyed by React Router's history key, so the
// browser's own back and forward keep each entry's origin. A reload or a barn
// switch (a full page load) clears them; so does a change of signed-in user.
const MAX_ORIGINS = 200;
const origins = new Map();
let last = null;
let lastUser;

const pathOnly = (path) => String(path || "").split(/[?#]/)[0].replace(/\/$/, "") || "/";

export const recordNavigation = ({ key, path, type, user }) => {
  if (user !== lastUser) {
    origins.clear();
    last = null;
    lastUser = user;
  }
  if (last && last.key !== key) {
    if (type === "PUSH") origins.set(key, last.path);
    else if (type === "REPLACE" && origins.has(last.key)) origins.set(key, origins.get(last.key));
    while (origins.size > MAX_ORIGINS) origins.delete(origins.keys().next().value);
  }
  last = { key, path };
};

export const originFor = (key) => origins.get(key) || null;

export const resetNavigationOrigins = () => {
  origins.clear();
  last = null;
  lastUser = undefined;
};

// A return target is a local application page (the sign-in return rules) that
// maps to a mounted feature, and is not the page itself.
export const safeReturnTarget = (candidate, currentPath) => {
  const safe = safeLoginReturnPath(candidate);
  if (!safe || !featureHomeForPath(pathOnly(safe))) return null;
  return pathOnly(safe) === pathOnly(currentPath) ? null : safe;
};

export const returnTargetFor = ({ pathname, search = "", state, key }) => {
  for (const candidate of [state?.from, originFor(key)]) {
    const target = safeReturnTarget(candidate, `${pathname}${search}`);
    if (target) return { to: target, origin: true };
  }
  const home = featureHomeForPath(pathname);
  return home && home !== pathOnly(pathname) ? { to: home, origin: false } : null;
};

function RoutedTracker({ user }) {
  const location = useLocation();
  const type = useNavigationType();
  // Recorded while rendering, not in an effect: the tracker renders before the
  // routes, so the page opened by this navigation already sees its origin.
  // Recording is idempotent per history key (a second render changes nothing).
  recordNavigation({ key: location.key, path: `${location.pathname}${location.search}${location.hash}`, type, user });
  return null;
}

// Mount once, before <Routes>, inside the router and the auth provider.
export function NavigationOriginTracker({ user }) {
  return useInRouterContext() ? <RoutedTracker user={user} /> : null;
}

export function useReturnTarget() {
  const location = useLocation();
  return returnTargetFor(location);
}
