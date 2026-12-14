// FF-27-R003: what a reviewer typed for a decision, after the server refuses it because something changed (409, or
// 404 for a version that is gone). The queue is read again. While the version is still listed its form is still on
// screen, and the answer typed into it stays: the two 409s below leave the version waiting (core/provider_directory.py
// decide), so the reviewer can read the notice and decide again without typing it twice. When the version has left
// the queue its form goes with it, and the next version opened starts empty.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import AdminDirectoryReview from "./AdminDirectoryReview";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockUser = { id: "admin-1", platform_role: "platform_admin" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
const mockConfig = { _expectedUser: "admin-1" };
const mockCapture = () => () => true;
const mockContext = { capture: mockCapture, requestConfig: mockConfig };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const QUEUE = "/admin/provider-directory/queue";
const MINE = "/directory/reviews/mine";
const REASON = "Reason (the provider sees this)";
// A waiting version as core/provider_directory.queue() lists it.
const version = (over = {}) => ({
  id: "plv_3", listing_id: "pls_1", provider_user_id: "p1", number: 3, status: "submitted", submitted_at: "2026-12-05T09:00:00+00:00",
  created_at: "2026-12-04T09:00:00+00:00", updated_at: "2026-12-04T09:00:00+00:00", decision: null,
  fields: { display_name: { value: "Avery Equine Vet", public: true }, phone: { value: "555-0100", public: false }, services: { value: ["Dentistry"], public: true } },
  ...over,
});
// Another provider's first version, waiting too.
const OTHER = version({ id: "plv_9", listing_id: "pls_4", provider_user_id: "p4", number: 1, submitted_at: "2026-12-06T09:00:00+00:00",
  created_at: "2026-12-06T08:00:00+00:00", updated_at: "2026-12-06T08:00:00+00:00",
  fields: { display_name: { value: "Brook Farrier", public: true } } });

let queue;
const queueReads = () => api.get.mock.calls.filter(([url]) => url === QUEUE).length;
const save = () => screen.getByTestId("admin-directory-decision-save");
async function typeADecision() {
  render(<AdminDirectoryReview />);
  fireEvent.click(await screen.findByTestId("admin-directory-row-plv_3"));
  fireEvent.click(screen.getByTestId("admin-directory-choose-publish"));
  fireEvent.change(screen.getByLabelText(REASON), { target: { value: "Meets the listing rules." } });
}

beforeEach(() => {
  jest.clearAllMocks();
  queue = () => Promise.resolve({ data: { items: [version()] } });
  api.get.mockImplementation((url) => {
    if (url === QUEUE) return queue();
    if (url === MINE) return Promise.resolve({ data: { items: [] } });
    return Promise.reject({ response: { status: 404, data: { detail: "Not Found" } } });
  });
});

// Each of these leaves the version waiting: the listing moved, or the provider's account lapsed. (decide()'s "Listing
// not found." is not reached in use: nothing in the application removes a listing row.)
test.each([
  [409, "The listing is restricted, withdrawn, or changed meanwhile; reload it."],
  [409, "The provider's account is not a current provider account."],
])("a decision refused while its version stays listed (%i %s) keeps what was typed", async (status, detail) => {
  api.post.mockRejectedValueOnce({ response: { status, data: { detail } } });
  await typeADecision();
  fireEvent.click(save());
  expect(await screen.findByTestId("admin-directory-decision-notice")).toHaveTextContent(`${detail} The queue was read again.`);
  await waitFor(() => expect(queueReads()).toBe(2));
  expect(screen.getByLabelText(REASON)).toHaveValue("Meets the listing rules.");
  expect(save()).toBeEnabled();   // Publish is still chosen
  expect(api.post).toHaveBeenCalledTimes(1);   // never sent again on its own
});

test("when the queue cannot be read again, the version stays listed and its form keeps what was typed", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "The provider's account is not a current provider account." } } });
  await typeADecision();
  queue = () => Promise.reject(new Error("Network Error"));
  fireEvent.click(save());
  expect(await screen.findByTestId("admin-directory-decision-notice")).toHaveTextContent(
    "The provider's account is not a current provider account. The queue could not be read again, so what is listed may be out of date.");
  expect(screen.getByLabelText(REASON)).toHaveValue("Meets the listing rules.");
  expect(save()).toBeEnabled();
});

test("when the version has left the queue, its form is gone and the next version opened starts empty", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "Only a submitted version is decided." } } });   // someone else decided it
  await typeADecision();
  queue = () => Promise.resolve({ data: { items: [OTHER] } });
  fireEvent.click(save());
  expect(await screen.findByTestId("admin-directory-decision-notice")).toHaveTextContent("Only a submitted version is decided. The queue was read again.");
  expect(screen.queryByTestId("admin-directory-row-plv_3")).toBeNull();
  expect(screen.queryByLabelText(REASON)).toBeNull();
  fireEvent.click(screen.getByTestId("admin-directory-row-plv_9"));
  expect(screen.getByLabelText(REASON)).toHaveValue("");
  expect(save()).toBeDisabled();   // nothing is chosen for this version yet
});
