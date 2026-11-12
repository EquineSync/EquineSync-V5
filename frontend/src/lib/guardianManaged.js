// Founder answer 13 (9 Nov 2026): a child's own login under 13 is locked once a guardian is linked. The server sends
// this exact text (backend/core/guardian_managed_login.py GUARDIAN_MANAGED_MESSAGE; a backend test pins the two equal)
// after the password and any second factor passed, and when a session ends mid-way. The sign-in page shows it so the
// child is not left on a blank screen.
export const GUARDIAN_MANAGED_MESSAGE = "This account is managed by your parent or guardian. Ask them to sign in to EquineSync.";
