// FF-22-R008: management reviews, chooses who takes over, and ends staff access, asked twice. The server decides what moves.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import StaffOffboardingCard from "./StaffOffboardingCard";

const preview = (extra) => ({ person: { id: "g1", name: "Gus" }, preview_version: "v1", counts: { received: 1, given: 0, open_work: 1, scheduled: 1 },
  access: { received: [{ kind: "staff_grant", id: "a", label: "invoice_authority" }], given: [] }, open_work: [{ kind: "task", id: "t", label: "Clean stalls" }],
  scheduled: [{ kind: "shift", id: "s", label: "Morning shift", start: "2026-11-05" }], replacement_candidates: [{ id: "w1", name: "Wren", role: "groom" }],
  truncated: [], limit_per_kind: 200, ...extra });
const serve = ({ caps = { enabled: true, can_preview: true, can_apply: true }, people = [{ id: "g1", name: "Gus", role: "groom", membership_status: "active" }] } = {}) =>
  api.get.mockImplementation((url) => url.endsWith("/capabilities") ? Promise.resolve({ data: caps }) : Promise.resolve({ data: { people } }));

const reviewed = async () => {
  fireEvent.change(await screen.findByTestId("staff-offboarding-person"), { target: { value: "g1" } });
  fireEvent.click(screen.getByTestId("staff-offboarding-review"));
  await screen.findByTestId("staff-offboarding-preview");
};
const confirmed = () => {
  fireEvent.change(screen.getByTestId("staff-offboarding-replacement"), { target: { value: "w1" } });
  fireEvent.change(screen.getByTestId("staff-offboarding-reason"), { target: { value: "Left the barn" } });
  fireEvent.click(screen.getByTestId("staff-offboarding-continue"));
};

beforeEach(() => { jest.resetAllMocks(); });

test("renders nothing without preview rights, and never reads the staff list", async () => {
  serve({ caps: { enabled: true, can_preview: false } });
  const { container } = render(<StaffOffboardingCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/staff-offboarding/capabilities"));
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("a failed staff list says so, and an empty one isn't a failure", async () => {
  api.get.mockImplementation((url) => url.endsWith("/capabilities") ? Promise.resolve({ data: { can_preview: true } }) : Promise.reject(new Error("offline")));
  const first = render(<StaffOffboardingCard />);
  expect(await screen.findByTestId("staff-offboarding-load-failed")).toBeInTheDocument();
  first.unmount();
  serve({ people: [] });
  render(<StaffOffboardingCard />);
  expect(await screen.findByTestId("staff-offboarding-none")).toBeInTheDocument();
});

test("the review shows what they hold, have open and have scheduled, and asks before anything ends", async () => {
  serve();
  api.post.mockResolvedValue({ data: preview() });
  render(<StaffOffboardingCard />);
  await reviewed();
  expect(api.post).toHaveBeenCalledWith("/staff-offboarding/preview", { staff_user_id: "g1" });
  expect(screen.getByTestId("staff-offboarding-received")).toHaveTextContent("invoice authority");
  expect(screen.getByTestId("staff-offboarding-work")).toHaveTextContent("Clean stalls");
  expect(screen.getByTestId("staff-offboarding-scheduled")).toHaveTextContent("Morning shift, 2026-11-05");
  expect(screen.getByTestId("staff-offboarding-continue")).toBeDisabled();           // a reason comes first
  confirmed();
  expect(screen.getByTestId("staff-offboarding-confirm")).toHaveTextContent("It can't be undone");
  expect(api.post).toHaveBeenCalledTimes(1);                                          // nothing sent yet
  fireEvent.click(screen.getByTestId("staff-offboarding-cancel"));
  expect(screen.queryByTestId("staff-offboarding-confirm")).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a person with nothing assigned says so", async () => {
  serve();
  api.post.mockResolvedValue({ data: preview({ counts: { received: 0, given: 0, open_work: 0, scheduled: 0 }, access: { received: [], given: [] }, open_work: [], scheduled: [] }) });
  render(<StaffOffboardingCard />);
  await reviewed();
  expect(screen.getByTestId("staff-offboarding-clear")).toHaveTextContent("Nothing is assigned to Gus.");
});

test("with ending switched off, the review still works and offers no way to end", async () => {
  serve({ caps: { enabled: true, can_preview: true, can_apply: false } });
  api.post.mockResolvedValue({ data: preview() });
  render(<StaffOffboardingCard />);
  await reviewed();
  expect(screen.getByTestId("staff-offboarding-review-only")).toBeInTheDocument();
  expect(screen.queryByTestId("staff-offboarding-continue")).toBeNull();
});

test("ending sends what was reviewed, shows what's left to do, and refreshes the list", async () => {
  serve();
  api.post.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/preview") ? preview() : { outcome: "ended",
    moved: [{ kind: "task", id: "t", label: "Clean stalls" }], refused: [], left: [{ kind: "shift", id: "s", label: "Morning shift", how: "Edit or remove the shift." }] } }));
  render(<StaffOffboardingCard />);
  await reviewed();
  confirmed();
  fireEvent.click(screen.getByTestId("staff-offboarding-apply"));
  expect(await screen.findByTestId("staff-offboarding-outcome")).toHaveTextContent("Gus's staff access here has ended.");
  expect(api.post.mock.calls[1][1]).toMatchObject({ staff_user_id: "g1", replacement_user_id: "w1", reason: "Left the barn", preview_version: "v1" });
  expect(api.post.mock.calls[1][1].request_id).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
  expect(api.post.mock.calls[1][1]).not.toHaveProperty("end_even_if_refused");
  expect(screen.getByTestId("staff-offboarding-moved")).toHaveTextContent("Clean stalls");
  expect(screen.getByTestId("staff-offboarding-left")).toHaveTextContent("Morning shift: Edit or remove the shift.");
  expect(screen.queryByTestId("staff-offboarding-apply")).toBeNull();
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url.endsWith("/people"))).toHaveLength(2));
});

test("refused work stops before the end; ending anyway is a separate choice with the same request", async () => {
  serve();
  api.post.mockImplementation((url, body) => Promise.resolve({ data: url.endsWith("/preview") ? preview() : body.end_even_if_refused ? { outcome: "ended", moved: [], refused: [], left: [] }
    : { outcome: "work_refused", moved: [], refused: [{ kind: "task", id: "t", label: "Clean stalls", message: "Still assigned" }], left: [] } }));
  render(<StaffOffboardingCard />);
  await reviewed();
  confirmed();
  fireEvent.click(screen.getByTestId("staff-offboarding-apply"));
  expect(await screen.findByTestId("staff-offboarding-outcome")).toHaveTextContent("hasn't ended");
  expect(screen.getByTestId("staff-offboarding-refused")).toHaveTextContent("Clean stalls: Still assigned");
  fireEvent.click(screen.getByTestId("staff-offboarding-anyway"));
  await waitFor(() => expect(screen.getByTestId("staff-offboarding-outcome")).toHaveTextContent("has ended"));
  const [first, second] = api.post.mock.calls.slice(1).map((call) => call[1]);
  expect(second.end_even_if_refused).toBe(true);
  expect(second.request_id).toBe(first.request_id);
});

test("if their work changed, the new review replaces the old and nothing is sent again by itself", async () => {
  serve();
  const changed = preview({ preview_version: "v2", open_work: [{ kind: "task", id: "n", label: "New task" }] });
  api.post.mockImplementation((url) => url.endsWith("/preview") ? Promise.resolve({ data: preview() })
    : Promise.reject({ response: { data: { detail: { code: "preview_changed", message: "This person's access or work changed.", preview: changed } } } }));
  render(<StaffOffboardingCard />);
  await reviewed();
  confirmed();
  fireEvent.click(screen.getByTestId("staff-offboarding-apply"));
  await waitFor(() => expect(screen.getByTestId("staff-offboarding-work")).toHaveTextContent("New task"));
  expect(toast.error).toHaveBeenCalledWith("This person's access or work changed.");
  expect(screen.queryByTestId("staff-offboarding-confirm")).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("a failed send keeps the request id; a changed reason gets a new one", async () => {
  serve();
  api.post.mockImplementation((url) => url.endsWith("/preview") ? Promise.resolve({ data: preview() }) : Promise.reject({ response: { data: { detail: "Try again" } } }));
  render(<StaffOffboardingCard />);
  await reviewed();
  confirmed();
  fireEvent.click(screen.getByTestId("staff-offboarding-apply"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Try again"));
  fireEvent.click(screen.getByTestId("staff-offboarding-apply"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  fireEvent.change(screen.getByTestId("staff-offboarding-reason"), { target: { value: "Moved away" } });
  fireEvent.click(screen.getByTestId("staff-offboarding-continue"));
  fireEvent.click(screen.getByTestId("staff-offboarding-apply"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(4));
  const ids = api.post.mock.calls.slice(1).map((call) => call[1].request_id);
  expect(ids[1]).toBe(ids[0]);
  expect(ids[2]).not.toBe(ids[0]);
});
