// FD11 (founder, 10 Nov 2026): a horse's documents follow it, keeping who filed each one and when. The server sends
// no name for a previous owner who was a minor or filed for one, so the label then says "a previous owner" only.
import { addedBy, revokedBy } from "./HorseDocumentsSection";
import { sharedByLabel } from "../pages/CareLedgerTab";

const AT = "2026-10-02T15:00:00+00:00";

test("a previous owner's filing names them and the date", () => {
  const d = { uploaded_by_role: "owner", filed_by_previous_owner: true, uploaded_by_name: "Sally Seller", uploaded_at: AT };
  expect(addedBy(d)).toBe(" · filed by a previous owner, Sally Seller, on Oct 2, 2026");
});

test("with no name sent, the filing says a previous owner only", () => {
  const d = { uploaded_by_role: "owner", filed_by_previous_owner: true, uploaded_by_name: null, created_at: AT };
  expect(addedBy(d)).toBe(" · filed by a previous owner on Oct 2, 2026");
});

test("the current owner's own filing and the provider and staff labels are unchanged", () => {
  expect(addedBy({ uploaded_by_role: "owner", filed_by_previous_owner: false, uploaded_by_name: "Bea Buyer" })).toBe("");
  expect(addedBy({ uploaded_by_role: "provider", uploaded_by_name: "Dr. Vet" })).toBe(" · added by Dr. Vet");
});

test("a previous owner's revocation says so, with the name only when sent", () => {
  expect(revokedBy({ revoked_by_previous_owner: true, revoked_by_name: "Sally Seller" })).toBe(" by a previous owner, Sally Seller");
  expect(revokedBy({ revoked_by_previous_owner: true, revoked_by_name: null })).toBe(" by a previous owner");
  expect(revokedBy({ revoked_by_previous_owner: false, revoked_by_name: "Bea Buyer" })).toBe(" by Bea Buyer");
});

test("provider words a previous owner released say so by role, never a guardian", () => {
  expect(sharedByLabel({ shared_by: "previous_owner", approved_at: AT, acting_for_minor: false }))
    .toBe("Shared by a previous owner on Oct 2, 2026");
  expect(sharedByLabel({ shared_by: "owner", acting_for_minor: true })).toBe("Shared by the owner's guardian");
  expect(sharedByLabel({ shared_by: "owner", acting_for_minor: false })).toBe("Shared by the owner");
});
