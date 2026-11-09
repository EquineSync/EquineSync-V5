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
  scheduled: [{ kind: "shift", id: "s", start: "2026-11-05T08:00:00+00:00" }], replacement_candidates: [{ id: "w1", name: "Wren", role: "groom" }],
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
  expect(screen.getByTestId("staff-offboarding-scheduled")).toHaveTextContent(/shift, 2026-11-05$/);
  expect(screen.getByTestId("staff-offboarding-continue")).toBeDisabled();           // a reason comes first
  confirmed();
  expect(screen.getByTestId("staff-offboarding-confirm")).toHaveTextContent("It can't be undone");
  expect(api.post).toHaveBeenCalledTimes(1);                                          // nothing sent yet
  fireEvent.click(screen.getByTestId("staff-offboarding-cancel"));
  expect(screen.queryByTestId("staff-offboarding-confirm")).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("open training enrollments are listed under their own heading and say they stay", async () => {
  serve();
  api.post.mockResolvedValue({ data: preview({ enrollments: [{ kind: "training_enrollment", id: "e1", label: "Spring Jumpers: Ace" }] }) });
  render(<StaffOffboardingCard />);
  await reviewed();
  const list = screen.getByTestId("staff-offboarding-enrollments");
  expect(list).toHaveTextContent("Training enrollments still open (1)");
  expect(list).toHaveTextContent("These stay in place. Ending their access doesn't end them.");
  expect(list).toHaveTextContent("Spring Jumpers: Ace");
});

test("the enrollments note comes from the server when it sends one", async () => {
  serve();
  api.post.mockResolvedValue({ data: preview({ enrollments_note: "These stay in place. Ending their access doesn't end them. Once they've left, only each horse's owner or a minor owner's guardian may end theirs.",
    enrollments: [{ kind: "training_enrollment", id: "e1", label: "Spring Jumpers: Ace" }] }) });
  render(<StaffOffboardingCard />);
  await reviewed();
  expect(screen.getByTestId("staff-offboarding-enrollments")).toHaveTextContent("only each horse's owner or a minor owner's guardian may end theirs.");
});

test("someone with only an open enrollment isn't described as having nothing assigned", async () => {
  serve();
  api.post.mockResolvedValue({ data: preview({ counts: { received: 0, given: 0, open_work: 0, scheduled: 0 }, access: { received: [], given: [] }, open_work: [], scheduled: [],
    enrollments: [{ kind: "training_enrollment", id: "e1", label: "Spring Jumpers: Ace" }] }) });
  render(<StaffOffboardingCard />);
  await reviewed();
  expect(screen.queryByTestId("staff-offboarding-clear")).not.toBeInTheDocument();
});

test("access that ended with trainer connections still open says so and offers another try", async () => {
  serve();
  api.post.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/preview") ? preview() : { outcome: "connections_open", moved: [], refused: [], left: [] } }));
  render(<StaffOffboardingCard />);
  await reviewed();
  confirmed();
  fireEvent.click(screen.getByTestId("staff-offboarding-apply"));
  expect(await screen.findByTestId("staff-offboarding-outcome")).toHaveTextContent("has ended, but their trainer connections didn't");
  expect(screen.getByTestId("staff-offboarding-retry")).toBeInTheDocument();
  expect(screen.queryByTestId("staff-offboarding-done")).not.toBeInTheDocument();
});

test("someone left with trainer connections open is offered after a reload, and finishing clears them", async () => {
  let open = [{ id: "g9", name: "Gus", request_id: "offboard-old" }];
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { can_preview: true, can_apply: true } : { people: [], unfinished: open } }));
  api.post.mockImplementation(async () => { open = []; return { data: { outcome: "ended_previously" } }; });
  render(<StaffOffboardingCard />);
  expect(await screen.findByTestId("staff-offboarding-unfinished-g9")).toHaveTextContent("Offboarding Gus didn't finish.");
  fireEvent.click(screen.getByTestId("staff-offboarding-finish-g9"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/staff-offboarding/finish", { request_id: "offboard-old" }));
  await waitFor(() => expect(screen.queryByTestId("staff-offboarding-unfinished-g9")).not.toBeInTheDocument());
});

test.each(["ended", "ended_previously"])("finishing that comes back %s is reported as done", async (outcome) => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { can_preview: true, can_apply: true } : { people: [], unfinished: [{ id: "g9", name: "Gus", request_id: "offboard-old" }] } }));
  api.post.mockResolvedValue({ data: { outcome } });
  render(<StaffOffboardingCard />);
  fireEvent.click(await screen.findByTestId("staff-offboarding-finish-g9"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Offboarding Gus has finished."));
  expect(toast.error).not.toHaveBeenCalled();
});

test.each(["connections_open", "work_moved_not_ended"])("finishing that comes back %s isn't reported as done", async (outcome) => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { can_preview: true, can_apply: true } : { people: [], unfinished: [{ id: "g9", name: "Gus", request_id: "offboard-old" }] } }));
  api.post.mockResolvedValue({ data: { outcome } });
  render(<StaffOffboardingCard />);
  fireEvent.click(await screen.findByTestId("staff-offboarding-finish-g9"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("That didn't finish for Gus. Try again."));
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.getByTestId("staff-offboarding-unfinished-g9")).toBeInTheDocument();
});

test("a run someone else already finished leaves the list on a failed try", async () => {
  let open = [{ id: "g9", name: "Gus", request_id: "offboard-old" }];
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { can_preview: true, can_apply: true } : { people: [], unfinished: open } }));
  api.post.mockImplementation(async () => { open = []; throw Object.assign(new Error("gone"), { response: { data: { detail: "Nothing is waiting to finish for that run." } } }); });
  render(<StaffOffboardingCard />);
  fireEvent.click(await screen.findByTestId("staff-offboarding-finish-g9"));
  await waitFor(() => expect(screen.queryByTestId("staff-offboarding-unfinished-g9")).not.toBeInTheDocument());
  expect(toast.error).toHaveBeenCalledWith("Nothing is waiting to finish for that run.");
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
    moved: [{ kind: "task", id: "t", label: "Clean stalls" }], refused: [], left: [{ kind: "shift", id: "s", how: "Edit or remove the shift." }] } }));
  render(<StaffOffboardingCard />);
  await reviewed();
  confirmed();
  fireEvent.click(screen.getByTestId("staff-offboarding-apply"));
  expect(await screen.findByTestId("staff-offboarding-outcome")).toHaveTextContent("Gus's staff access here has ended.");
  expect(api.post.mock.calls[1][1]).toMatchObject({ staff_user_id: "g1", replacement_user_id: "w1", reason: "Left the barn", preview_version: "v1" });
  expect(api.post.mock.calls[1][1].request_id).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
  expect(api.post.mock.calls[1][1]).not.toHaveProperty("end_even_if_refused");
  expect(screen.getByTestId("staff-offboarding-moved")).toHaveTextContent("Clean stalls");
  expect(screen.getByTestId("staff-offboarding-left")).toHaveTextContent("shift: Edit or remove the shift.");
  expect(screen.queryByTestId("staff-offboarding-apply")).toBeNull();
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url.endsWith("/people"))).toHaveLength(2));
});

test("refused work stops before the end; ending anyway carries a fresh review, the same request, and keeps what moved", async () => {
  serve();
  let reviews = 0;
  api.post.mockImplementation((url, body) => Promise.resolve({ data: url.endsWith("/preview") ? preview({ preview_version: `v${++reviews}` })
    : body.end_even_if_refused ? { outcome: "ended", moved: [], refused: [], left: [] }
    : { outcome: "work_refused", moved: [{ kind: "task", id: "m", label: "Moved one" }], refused: [{ kind: "task", id: "t", label: "Clean stalls", code: "still_assigned", message: "Run again with a new request id." }], left: [] } }));
  render(<StaffOffboardingCard />);
  await reviewed();
  confirmed();
  fireEvent.click(screen.getByTestId("staff-offboarding-apply"));
  expect(await screen.findByTestId("staff-offboarding-outcome")).toHaveTextContent("hasn't ended");
  const refused = screen.getByTestId("staff-offboarding-refused");
  expect(refused).toHaveTextContent("Clean stalls: Still assigned to this person. Move it by hand, then try again.");
  expect(refused).not.toHaveTextContent("request id");
  await waitFor(() => expect(reviews).toBe(2));                                       // the work moved, so the review did too
  expect(screen.getByTestId("staff-offboarding-reason")).toBeDisabled();              // a result stands for what was confirmed
  expect(screen.getByTestId("staff-offboarding-replacement")).toBeDisabled();
  expect(screen.queryByTestId("staff-offboarding-continue")).toBeNull();
  await waitFor(() => expect(screen.getByTestId("staff-offboarding-anyway")).toBeEnabled());
  fireEvent.click(screen.getByTestId("staff-offboarding-anyway"));
  await waitFor(() => expect(screen.getByTestId("staff-offboarding-outcome")).toHaveTextContent("has ended"));
  const [first, , second] = api.post.mock.calls.slice(1).map((call) => call[1]);
  expect(second.end_even_if_refused).toBe(true);
  expect(second.request_id).toBe(first.request_id);
  expect(second.preview_version).toBe("v2");
  expect(first.preview_version).toBe("v1");
  expect(screen.getByTestId("staff-offboarding-moved")).toHaveTextContent("Moved one");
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

test("work that moved without the access ending says so, and tries again even when they can't be reviewed", async () => {
  serve();
  let applied = 0;
  api.post.mockImplementation((url) => {
    if (url.endsWith("/apply")) return Promise.resolve({ data: ++applied === 1
      ? { outcome: "work_moved_not_ended", identity: { message: "IDENTITY_FEATURES=barn_staff_end" }, moved: [{ kind: "task", id: "m", label: "Moved one" }], refused: [], left: [] }
      : { outcome: "ended", moved: [], refused: [], left: [], note: "Their work here was not re-read." } });
    return applied ? Promise.reject({ response: { status: 404, data: { detail: "No staff member of this barn has that id." } } }) : Promise.resolve({ data: preview() });
  });
  render(<StaffOffboardingCard />);
  await reviewed();
  confirmed();
  fireEvent.click(screen.getByTestId("staff-offboarding-apply"));
  const outcome = await screen.findByTestId("staff-offboarding-outcome");
  expect(outcome).toHaveTextContent("Their work moved, but their access didn't end.");
  expect(outcome).not.toHaveTextContent("IDENTITY_FEATURES");
  await waitFor(() => expect(screen.getByTestId("staff-offboarding-retry")).toBeEnabled());
  expect(screen.getByTestId("staff-offboarding-again")).toBeEnabled();               // a refused handover can still be changed
  fireEvent.click(screen.getByTestId("staff-offboarding-retry"));
  await waitFor(() => expect(screen.getByTestId("staff-offboarding-outcome")).toHaveTextContent("has ended"));
  expect(screen.getByTestId("staff-offboarding-note")).toBeInTheDocument();
  expect(screen.getByTestId("staff-offboarding-moved")).toHaveTextContent("Moved one");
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
