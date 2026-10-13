// This module deliberately has no API dependency: auth failures must be able
// to seal local work without starting another authenticated request.
const participants = new Set();
let leaveHandler = null;

export const registerRecoveryLifecycle = (participant) => {
  participants.add(participant);
  return () => participants.delete(participant);
};
export const setRecoveryLeaveHandler = (handler) => {
  leaveHandler = handler;
  return () => { if (leaveHandler === handler) leaveHandler = null; };
};
export const requestRecoveryLeave = (action) => leaveHandler ? leaveHandler(action) : action();
export const sealRecovery = async () => {
  // All sessions are sealed even if one local journal fails. Callers decide
  // whether a voluntary transition may proceed; forced expiry always locks.
  const results = await Promise.allSettled([...participants].map((p) => p.seal()));
  return results.every((r) => r.status === "fulfilled" && r.value !== false);
};
