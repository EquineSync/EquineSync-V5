import { platformDashboardFirst } from "./roleLanding";

// The profile and the optional history are separate server projections (FF-16-R001/R009).
export const PROFILE_STAFF = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"];
export const PROFILE_READERS = [...PROFILE_STAFF, "parent", "horse_owner", "rider"];
export const riderProfilePath = id => `/rider-profiles/${encodeURIComponent(id)}`;
export const profileStaff = user => PROFILE_STAFF.includes(user?.role) && !platformDashboardFirst(user);
