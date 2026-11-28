import { platformDashboardFirst } from "./roleLanding";

// The profile and the optional history are separate server projections (FF-16-R001/R009).
export const PROFILE_DIRECTORY_ROLES = ["admin", "barn_owner", "barn_manager", "trainer"];
const PROFILE_STAFF = [...PROFILE_DIRECTORY_ROLES, "groom", "working_student"];
export const PROFILE_READERS = [...PROFILE_STAFF, "parent", "horse_owner", "rider"];
export const riderProfilePath = id => `/rider-profiles/${encodeURIComponent(id)}`;
export const profileStaff = user => PROFILE_STAFF.includes(user?.role) && !platformDashboardFirst(user);
export const canBrowseRiderDirectory = user => PROFILE_DIRECTORY_ROLES.includes(user?.role) && !platformDashboardFirst(user);
