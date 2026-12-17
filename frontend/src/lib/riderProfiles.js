import { platformDashboardFirst } from "./roleLanding";

// The profile and the optional history are separate server projections (FF-16-R001/R009).
export const PROFILE_DIRECTORY_ROLES = ["admin", "barn_owner", "barn_manager", "trainer"];
export const PROFILE_READERS = [...PROFILE_DIRECTORY_ROLES, "parent", "horse_owner", "rider"];
export const riderProfilePath = id => `/rider-profiles/${encodeURIComponent(id)}`;
export const canBrowseRiderDirectory = user => PROFILE_DIRECTORY_ROLES.includes(user?.role) && !platformDashboardFirst(user);
