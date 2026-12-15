import React from "react";
import { act, fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, Link } from "react-router-dom";
import RiderProfiles from "./RiderProfiles";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
const root = "/riders/r1";
const profile = {
  rider: { id: "r1", full_name: "Casey Rider", age_band: "minor_13_to_17" }, relationship: "guardian",
  trainer: { name: "Robin Trainer" }, lessons: { upcoming: 2, recent: 1, recent_days: 90, next_start_time: "2026-11-21T20:00:00Z", truncated: false },
  horses: [{ id: "h1", name: "Raven", lessons: 3, source: "recorded_lessons" }], barn_timezone: "America/Chicago",
  practice: { active_items: 2 }, horses_note: "Horses recorded on this rider's lessons in the last 90 days and ahead. Riding a horse is not owning it.",
  trainer_notes: "PRIVATE TRAINER NOTE", medical: "PRIVATE HEALTH VALUE", price_cents: "PRIVATE PRICE",
};
const first = { key: "event_result:one", kind: "event_result", date: "2026-11-01", discipline: "Jumping", title: "Fall Classic",
  source: { kind: "show_office_results", reference: "Signed results" }, values: { outcome: "completed", score: 0, faults: 0, placing: 1 }, not_applicable: [] };
const second = { ...first, key: "event_result:two", date: "2026-11-10", title: "County Show",
  source: { kind: "trainer_observed", reference: "Show sheet" }, values: { outcome: "eliminated", score: null, faults: 4, placing: null }, not_applicable: ["placing"] };
const history = { rider_id: "r1", pieces: [second, first], gaps: [], score: null, note: "Each piece is shown as recorded." };
const comparison = { rider_id: "r1", groups: [{ kind: "event_result", discipline: "Jumping", fields: ["score", "faults", "placing"],
  pieces: [{ ...first, unknown: [] }, { ...second, unknown: ["score"] }] }], notes: ["Each piece is shown as recorded."], score: null };
let replies;
const failure = status => Promise.reject({ response: { status, data: { detail: "PRIVATE REFUSAL" } } });
const show = (role = "parent", path = "/rider-profiles/r1") => {
  useAuth.mockReturnValue({ user: { id: "reader", barn_id: "b", role } });
  return render(<MemoryRouter initialEntries={[path]}><Link to="/rider-profiles/r2">Switch rider</Link>
    <Routes><Route path="/rider-profiles" element={<RiderProfiles />} /><Route path="/rider-profiles/:riderId" element={<RiderProfiles />} /></Routes>
  </MemoryRouter>);
};
beforeEach(() => {
  jest.clearAllMocks();
  replies = { "/practice/available": { available: true }, [root + "/profile"]: profile, [root + "/history"]: history,
    [root + "/history/compare"]: comparison, "/riders": [{ id: "r1", full_name: "Casey Rider" }] };
  api.get.mockImplementation(async (url, config) => {
    const answer = replies[url];
    if (!answer) throw Error("Unexpected read " + url);
    return { data: typeof answer === "function" ? await answer(config) : answer };
  });
});

test("FF-16-R001 displays the returned identity, trainer, lesson context and recorded horses independently of ownership", async () => {
  show();
  expect(await screen.findByRole("heading", { name: "Casey Rider" })).toBeInTheDocument();
  expect(screen.queryByText("Age 13–17")).toBeInTheDocument();
  for (const text of [/Robin Trainer/, /Guardian/, /Raven/, /2:00 PM/i]) expect(screen.queryByText(text)).not.toBeNull();
  expect(screen.getByText(/last 90 days and ahead/)).toBeInTheDocument();
  expect(screen.queryByText(/PRIVATE/)).not.toBeInTheDocument();
});

test("FF-16-R001 guardian details and dates of birth follow the staff projection and omitted fields stay out", async () => {
  replies[root + "/profile"] = { ...profile, relationship: "staff", rider: { ...profile.rider, birthdate: "2010-02-03" },
    guardians: [{ name: "Sam Guardian", consent: "granted", scopes: ["LESSON_PARTICIPATION"] }] };
  show("trainer");
  expect(await screen.findByText("Sam Guardian")).toBeInTheDocument();
  expect(screen.getByText(/2010-02-03/)).toBeInTheDocument();
  expect(screen.getByText(/lesson participation/i)).toBeInTheDocument();
  expect(screen.queryByText(/PRIVATE/)).not.toBeInTheDocument();
});

test("FF-16-R001 a minor keeps their own profile when history is refused, with no guardian or comparison entry", async () => {
  const { practice, ...own } = profile;
  replies[root + "/profile"] = { ...own, relationship: "self" };
  replies[root + "/history"] = () => failure(403);
  show("rider");
  await screen.findByText(/history is unavailable/i);
  expect(screen.queryByRole("heading", { name: "Casey Rider" })).not.toBeNull();
  expect(screen.queryByRole("heading", { name: "Guardians" })).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /compare/i })).toBeNull();
  expect(screen.queryByText(/practice items|PRIVATE/i)).toBeNull();
});

test.each(["barn_owner", "admin", "barn_manager", "trainer"])("FF-16-R001 %s can choose a rider from the staff directory", async role => {
  replies[root + "/profile"] = { ...profile, relationship: "staff" };
  show(role, "/rider-profiles");
  await act(async () => {});
  const link = screen.queryByRole("link", { name: "Casey Rider" });
  expect(link?.getAttribute("href")).toBe("/rider-profiles/r1");
  fireEvent.click(link);
  await screen.findByRole("heading", { name: "Casey Rider" });
  expect(screen.queryByText("Barn staff")).toBeInTheDocument();
  expect(api.get.mock.calls.filter(([url]) => url === root + "/profile")).toHaveLength(1);
});
test.each(["working_student", "groom", "parent", "horse_owner", "rider", "veterinarian"])("FF-16-R001 %s is never offered the staff rider directory", async role => {
  show(role, "/rider-profiles");
  await act(async () => {});
  expect(screen.queryByText(/unavailable/i)).not.toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/riders");
  expect(screen.queryByRole("link", { name: "Casey Rider" })).not.toBeInTheDocument();
});

test.each([403, 404])("FF-16-R001 a refused directory availability read (%s) names the unavailable directory", async status => {
  replies["/practice/available"] = () => failure(status);
  show("trainer", "/rider-profiles");
  await act(async () => {});
  expect(screen.queryByRole("status")).toHaveTextContent(/^Rider directory is unavailable\.$/);
  expect(api.get.mock.calls.map(([url]) => url)).toEqual(["/practice/available"]);
  expect(screen.queryByText(/PRIVATE REFUSAL/)).not.toBeInTheDocument();
});

test.each([[0, "0 lessons"], [1, "1 lesson"], [2, "2 lessons"]])(
  "FF-16-R001 the recent lesson count reads %s with the matching noun", async (recent, count) => {
    replies[root + "/profile"] = { ...profile, lessons: { ...profile.lessons, recent } };
    show();
    await screen.findByRole("heading", { name: "Casey Rider" });
    expect(screen.queryByText(count + " in the last 90 days · 2 upcoming")).not.toBeNull();
  });

test("FF-16-R001 switch off or refused profile never falls through to history", async () => {
  replies[root + "/profile"] = () => failure(404);
  show();
  expect(await screen.findByText(/profile is unavailable/i)).toBeInTheDocument();
  expect(screen.queryByText(/Casey Rider|PRIVATE/)).toBeNull();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain(root + "/history");
});

test("FF-16-R001 loading, retry after a failed read, and the empty lesson horse list have distinct words", async () => {
  let reject;
  replies[root + "/profile"] = () => new Promise((_res, no) => { reject = no; });
  show();
  expect(await screen.findByText(/loading.*profile/i)).toBeInTheDocument();
  await act(async () => reject(Error("offline")));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeInTheDocument());
  const retry = screen.getByRole("button", { name: "Try again" });
  expect(screen.queryByText(/no horses/i)).toBeNull();
  replies[root + "/profile"] = { ...profile, horses: [] };
  fireEvent.click(retry);
  expect(await screen.findByText(/no horses.*recorded/i)).toBeInTheDocument();
});

test("FF-16-R009 identifies actual pieces by date, discipline and source; comparison preserves zero, unknown, and not applicable", async () => {
  show();
  const a = await screen.findByRole("checkbox", { name: /Fall Classic/ });
  const b = screen.getByRole("checkbox", { name: /County Show/ });
  const compare = screen.getByRole("button", { name: /compare/i });
  expect(compare).toBeDisabled();
  fireEvent.click(a); fireEvent.click(b); fireEvent.click(compare);
  await screen.findByRole("heading", { name: "Comparison" });
  const table = screen.queryByRole("table", { name: /Jumping/i });
  expect(table).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Comparison" })).toHaveFocus();
  expect(api.get.mock.calls.filter(([url]) => url.endsWith("/compare"))).toHaveLength(1);
  expect(api.get.mock.calls.find(([url]) => url.endsWith("/compare"))[1].params.select).toBe("event_result:one,event_result:two");
  const cells = row => within(table).getAllByRole("row").find(tr => tr.querySelector("th")?.textContent === row);
  expect(Array.from(cells("Score").querySelectorAll("td"), cell => cell.textContent)).toEqual(["0", "Unknown"]);
  expect(cells("Placing")?.lastElementChild?.textContent).toBe("Not applicable");
  expect(screen.getAllByText(/Signed results/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/2026-11-01/).length).toBeGreaterThan(0);
  expect(screen.queryByText(/overall score\s*[:0-9]|safe to ride|clinical recommendation/i)).toBeNull();
});

test("FF-16-R009 uses separate server groups for different kinds or disciplines and labels rider self-reports", async () => {
  const practice = { ...second, kind: "self_report", key: "practice_report:two", discipline: null, title: "Pole practice",
    source: { kind: "rider_self_report", reference: null }, values: {} };
  replies[root + "/history"] = { ...history, pieces: [first, practice] };
  replies[root + "/history/compare"] = { ...comparison, groups: [
    { discipline: "Jumping", kind: first.kind, fields: ["faults"], pieces: [{ ...first, unknown: [] }] },
    { discipline: "Not recorded", kind: practice.kind, fields: [], pieces: [{ ...practice, unknown: [] }] }] };
  show();
  fireEvent.click(await screen.findByRole("checkbox", { name: /Fall Classic/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /Pole practice/ }));
  fireEvent.click(screen.getByRole("button", { name: /compare/i }));
  await screen.findByRole("heading", { name: "Comparison" });
  expect(screen.queryByRole("table", { name: /Jumping/ })).toBeInTheDocument();
  const report = screen.queryByRole("table", { name: /Not recorded.*self.report/i });
  expect(report).not.toBeNull();
  expect(within(report).queryByRole("row", { name: /Source Rider self-report/ })).not.toBeNull();
});

test.each([["guardian", "parent"], ["staff", "trainer"]])(
  "FF-16-R009 an empty %s history with a returned gap describes only what is shown", async (relationship, role) => {
    replies[root + "/profile"] = { ...profile, relationship };
    replies[root + "/history"] = { ...history, pieces: [], gaps: ["Event results are not switched on here."] };
    show(role);
    await act(async () => {});
    expect(screen.queryByText("Event results are not switched on here.")).not.toBeNull();
    expect(screen.queryByText("No recorded history is shown here for this rider.")).not.toBeNull();
    expect(screen.queryByText("No recorded history for this rider.")).not.toBeInTheDocument();
  });

test.each([
  ["guardian", "parent", "No recorded history is available to you for this rider."],
  ["staff", "trainer", "No recorded history for this rider."],
])("FF-16-R009 an empty %s history without gaps describes its own projection", async (relationship, role, message) => {
  replies[root + "/profile"] = { ...profile, relationship };
  replies[root + "/history"] = { ...history, pieces: [], gaps: [] };
  show(role);
  await act(async () => {});
  expect(screen.queryByText(message)).not.toBeNull();
});

test("FF-16-R009 an ended sign-in on comparison clears profile and history and offers sign-in", async () => {
  replies[root + "/history/compare"] = () => failure(401);
  show();
  fireEvent.click(await screen.findByRole("checkbox", { name: /Fall Classic/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /County Show/ }));
  fireEvent.click(screen.getByRole("button", { name: /compare/i }));
  await waitFor(() => expect(screen.queryByRole("link", { name: "Sign in again" })).toHaveAttribute("href", "/login"));
  expect(screen.queryAllByText(/Casey Rider|Fall Classic|Signed results|PRIVATE/)).toHaveLength(0);
});

test("FF-16-R009 a late history read cannot display the previous rider after navigation", async () => {
  let finish;
  replies[root + "/history"] = () => new Promise(resolve => { finish = resolve; });
  replies["/riders/r2/profile"] = { ...profile, rider: { ...profile.rider, id: "r2", full_name: "Jordan Rider" } };
  replies["/riders/r2/history"] = { ...history, rider_id: "r2", pieces: [{ ...first, title: "Jordan’s lesson" }] };
  show();
  await screen.findByText(/loading.*history/i);
  fireEvent.click(screen.getByRole("link", { name: "Switch rider" }));
  await screen.findByRole("checkbox", { name: /Jordan’s lesson/ });
  await act(async () => finish(history));
  expect(screen.getByRole("heading", { name: "Jordan Rider" })).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: /Jordan’s lesson/ })).toBeInTheDocument();
  expect(screen.queryByText(/Casey Rider|Fall Classic/)).not.toBeInTheDocument();
});

test("FF-16-R001 a missing barn timezone cannot turn into a viewer-local lesson time", async () => {
  replies[root + "/profile"] = { ...profile, barn_timezone: null };
  show();
  await screen.findByRole("heading", { name: "Casey Rider" });
  expect(screen.queryByText(/Next lesson/)?.textContent).toContain("Barn time unavailable");
});

test("FF-16-R009 a mismatched history is retryable without losing the permitted profile", async () => {
  replies[root + "/history"] = { ...history, rider_id: "r2", pieces: [{ ...first, title: "Different rider's record" }] };
  show();
  await screen.findByRole("heading", { name: "Casey Rider" });
  await act(async () => {});
  expect(screen.queryByText("Different rider's record")).toBeNull();
  await waitFor(() => expect(screen.queryByRole("alert")?.textContent || "").toContain("Rider history could not be loaded"));
  replies[root + "/history"] = history;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.queryByRole("checkbox", { name: /Fall Classic/ })).not.toBeNull());
  expect(api.get.mock.calls.filter(([url]) => url.endsWith("/profile"))).toHaveLength(1);
});

async function compareTwo() {
  fireEvent.click(await screen.findByRole("checkbox", { name: /Fall Classic/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /County Show/ }));
  const button = screen.getByRole("button", { name: /compare selected records/i });
  fireEvent.click(button);
  return button;
}

test("FF-16-R009 comparison accepts only the selected records and can retry a mismatched response", async () => {
  replies[root + "/history/compare"] = { ...comparison, groups: [{ ...comparison.groups[0],
    pieces: [first, { ...second, key: "event_result:previous", title: "Previous comparison" }] }] };
  show();
  await compareTwo();
  await act(async () => {});
  expect(screen.queryByText("Previous comparison")).toBeNull();
  await waitFor(() => expect(screen.queryByRole("alert")?.textContent || "").toContain("Comparison could not be loaded"));
  replies[root + "/history/compare"] = comparison;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.queryByRole("heading", { name: "Comparison" })).not.toBeNull());
});

test("FF-16-R009 one comparison stays pending and exposes only the public measurement fields", async () => {
  let finish;
  replies[root + "/history/compare"] = () => new Promise(resolve => { finish = resolve; });
  show();
  const button = await compareTwo();
  expect(button).toBeDisabled();
  fireEvent.click(button);
  const group = comparison.groups[0];
  await act(async () => finish({ ...comparison, groups: [{ ...group, fields: [...group.fields, "private_amount"],
    pieces: group.pieces.map(piece => ({ ...piece, values: { ...piece.values, private_amount: "PRIVATE AMOUNT" } })) }] }));
  await screen.findByRole("heading", { name: "Comparison" });
  expect(screen.queryAllByText(/private amount/i)).toHaveLength(0);
  expect(api.get.mock.calls.filter(([url]) => url.endsWith("/compare"))).toHaveLength(1);
});

test("FF-16-R001 a malformed guardian list is retryable and does not draw any rider details", async () => {
  replies[root + "/profile"] = { ...profile, relationship: "staff", guardians: [{ name: "Sam Guardian", scopes: "not a list" }] };
  show("trainer");
  await act(async () => {});
  await waitFor(() => expect(screen.queryByRole("alert")?.textContent || "").toContain("Rider profile could not be loaded"));
  expect(screen.queryByRole("heading", { name: "Casey Rider" })).toBeNull();
});

test("FF-16-R009 malformed history values cannot become a successful empty answer", async () => {
  replies[root + "/history"] = { ...history, pieces: [{ ...first, values: null }] };
  show();
  await screen.findByRole("heading", { name: "Casey Rider" });
  await act(async () => {});
  await waitFor(() => expect(screen.queryByRole("alert")?.textContent || "").toContain("Rider history could not be loaded"));
  expect(screen.queryByText(/no recorded history/i)).toBeNull();
});

test.each(["groom", "working_student"])("FF-16-R001 %s opening a typed detail URL sees unavailable without reading the rider", async role => {
  replies[root + "/profile"] = { ...profile, relationship: "staff" };
  show(role, "/rider-profiles/r1");
  await act(async () => {});
  expect(api.get).not.toHaveBeenCalled();
  expect(screen.queryByRole("status")).toHaveTextContent(/unavailable/i);
  expect(screen.queryByRole("heading", { name: "Casey Rider" })).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Rider profiles" })).not.toBeInTheDocument();
});

test.each([["guardian", "parent"], ["self", "rider"], ["account_holder", "horse_owner"]])(
  "FF-16-R001 the %s projection hides staff-only birthdate and guardians even if the fields arrive", async (relationship, role) => {
    replies[root + "/profile"] = { ...profile, relationship, rider: { ...profile.rider, age_band: "unknown", birthdate: "2010-02-03" },
      guardians: [{ name: "Sam Guardian", consent: "granted", scopes: ["LESSON_PARTICIPATION"] }] };
    show(role);
    await screen.findByRole("heading", { name: "Casey Rider" });
    expect(screen.queryByRole("link", { name: "My lessons" })).toHaveAttribute("href", "/my-lessons");
    expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/riders");
    expect(screen.queryByText(/2010-02-03/)).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Guardians" })).not.toBeInTheDocument();
    expect(screen.queryByText("Sam Guardian")).not.toBeInTheDocument();
    expect(screen.queryByText("Age band not known")).not.toBeNull();
  });

test.each([["trainer", "staff"], ["parent", "guardian"]])(
  "FF-16-R001 the %s reader sees the unknown age band named explicitly", async (role, relationship) => {
    replies[root + "/profile"] = { ...profile, relationship, rider: { ...profile.rider, age_band: "unknown" } };
    show(role);
    await screen.findByRole("heading", { name: "Casey Rider" });
    expect(screen.queryByText("Age band not known")).not.toBeNull();
    expect(screen.queryByText("Age not recorded")).not.toBeInTheDocument();
  });

test("FF-16-R001 an unknown staff age band never says age is unrecorded beside a visible date of birth", async () => {
  replies[root + "/profile"] = { ...profile, relationship: "staff", rider: { ...profile.rider, age_band: "unknown", birthdate: "2010-02-03" } };
  show("trainer");
  await screen.findByRole("heading", { name: "Casey Rider" });
  expect(screen.queryByText("Date of birth · 2010-02-03")).not.toBeNull();
  expect(screen.queryByText("Age band not known")).not.toBeInTheDocument();
});

test.each([["2026-11-10", "Lesson · 2026-11-10"], [null, "Lesson · Date unknown"]])(
  "FF-16-R009 checkboxes and comparison columns distinguish same-title records with returned dates or an unknown date (%s)",
  async (secondDate, secondName) => {
    const pieces = [first.date, secondDate].map((date, i) => ({
      key: "lesson:" + i, kind: "lesson_completed_by_trainer", title: "Lesson", date, discipline: null,
      source: { kind: "trainer_record" }, values: { trainer_rating: i + 1 },
    }));
    replies[root + "/history"] = { ...history, pieces };
    replies[root + "/history/compare"] = { ...comparison, groups: [
      { kind: "lesson_completed_by_trainer", discipline: "Not recorded", fields: ["trainer_rating"], pieces },
    ] };
    show();
    await screen.findAllByRole("checkbox");
    const firstName = "Lesson · 2026-11-01";
    const firstChoice = screen.queryByRole("checkbox", { name: firstName });
    const secondChoice = screen.queryByRole("checkbox", { name: secondName });
    expect(firstChoice).not.toBeNull();
    expect(secondChoice).not.toBeNull();
    fireEvent.click(firstChoice);
    fireEvent.click(secondChoice);
    fireEvent.click(screen.getByRole("button", { name: "Compare selected records" }));
    const table = within(await screen.findByRole("table", { name: /Completed lesson/ }));
    expect(table.queryByRole("columnheader", { name: firstName })).not.toBeNull();
    expect(table.queryByRole("columnheader", { name: secondName })).not.toBeNull();
  });

test.each([["2026-11-01", "2026-11-01"], [null, "Date unknown"]])(
  "FF-16-R009 duplicate titles and dates (%s) keep their list identity when two of three records are compared in another order",
  async (date, dateText) => {
    const pieces = ["first", "second", "third"].map((id, i) => ({
      key: "lesson:" + id, kind: "lesson_completed_by_trainer", title: "Lesson", date, discipline: null,
      source: { kind: "trainer_record" }, values: { trainer_rating: i + 1 },
    }));
    replies[root + "/history"] = { ...history, pieces };
    replies[root + "/history/compare"] = { ...comparison, groups: [
      { discipline: "Not recorded", kind: pieces[0].kind, fields: ["trainer_rating"], pieces: [pieces[0], pieces[2]] },
    ] };
    show();
    await screen.findAllByRole("checkbox");
    const names = [1, 2, 3].map(i => `Lesson · ${dateText} · record ${i} of 3`);
    const choices = names.map(name => screen.queryByRole("checkbox", { name }));
    expect(choices.map(Boolean)).toEqual([true, true, true]);
    fireEvent.click(choices[2]);
    fireEvent.click(choices[0]);
    fireEvent.click(screen.getByRole("button", { name: "Compare selected records" }));
    const table = within(await screen.findByRole("table"));
    expect(api.get.mock.calls.find(([url]) => url.endsWith("/compare"))[1].params.select).toBe("lesson:third,lesson:first");
    const headers = table.getAllByRole("columnheader");
    expect(table.queryByRole("columnheader", { name: names[0] })).toBe(headers[1]);
    expect(table.queryByRole("columnheader", { name: names[2] })).toBe(headers[2]);
    expect(table.queryByRole("columnheader", { name: names[1] })).toBeNull();
    expect(headers.slice(1).map(header => header.textContent)).toEqual([names[0], names[2]]);
  });

test("FF-16-R009 publication changes require an explicitly outdated published result", async () => {
  const cases = [
    [{ published: true }, "Published"],
    [{ published: true, published_is_current: null }, "Published"],
    [{ published: true, published_is_current: true }, "Published"],
    [{ published: true, published_is_current: false }, "Changes since publication"],
    [{ published: false, published_is_current: false }, "Unpublished"],
    [{ published: null, published_is_current: false }, null],
  ];
  replies[root + "/profile"] = { ...profile, relationship: "staff" };
  replies[root + "/history"] = { ...history, pieces: cases.map(([metadata], i) => ({
    ...first, key: "event_result:" + i, title: "Show " + i, ...metadata,
  })) };
  show("trainer");
  const choices = await screen.findAllByRole("checkbox");
  const statuses = choices.map(choice => within(choice.closest("li"))
    .queryByText(/^(Published|Unpublished|Changes since publication)$/)?.textContent ?? null);
  expect(statuses).toEqual(cases.map(([, expected]) => expected));
});

test.each([
  ["profile", root + "/profile", "parent", "/rider-profiles/r1"],
  ["history", root + "/history", "parent", "/rider-profiles/r1"],
  ["directory", "/riders", "trainer", "/rider-profiles"],
])("FF-16-R001 a 401 from the %s clears the entire rider workspace", async (_label, path, role, page) => {
  let expire;
  replies[path] = () => new Promise((_resolve, reject) => { expire = () => reject({ response: { status: 401 } }); });
  show(role, page);
  await waitFor(() => expect(expire).toBeDefined());
  if (path.endsWith("/history")) expect(screen.queryByRole("heading", { name: "Casey Rider" })).toBeInTheDocument();
  await act(async () => expire());
  expect(screen.queryByRole("link", { name: "Sign in again" })?.getAttribute("href")).toBe("/login");
  expect(screen.queryByRole("main")).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Casey Rider" })).not.toBeInTheDocument();
});

test("FF-16-R009 a 401 from a deselected comparison clears a newer displayed comparison in the same sign-in", async () => {
  let rejectOld;
  replies[root + "/history/compare"] = () => new Promise((_resolve, reject) => { rejectOld = reject; });
  show();
  await compareTwo();
  await waitFor(() => expect(rejectOld).toBeDefined());
  const choice = screen.getByRole("checkbox", { name: /Fall Classic/ });
  fireEvent.click(choice);
  replies[root + "/history/compare"] = comparison;
  fireEvent.click(choice);
  fireEvent.click(screen.getByRole("button", { name: /compare selected records/i }));
  await screen.findByRole("heading", { name: "Comparison" });
  await act(async () => rejectOld({ response: { status: 401 } }));
  expect(screen.queryByRole("link", { name: "Sign in again" })?.getAttribute("href")).toBe("/login");
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Casey Rider" })).not.toBeInTheDocument();
});

test("FF-16-R001 a 401 from a previous rider locks the current rider in the same sign-in", async () => {
  let rejectOld;
  replies[root + "/history"] = () => new Promise((_resolve, reject) => { rejectOld = reject; });
  replies["/riders/r2/profile"] = { ...profile, rider: { ...profile.rider, id: "r2", full_name: "Jordan Rider" } };
  replies["/riders/r2/history"] = { ...history, rider_id: "r2", pieces: [] };
  show();
  await waitFor(() => expect(rejectOld).toBeDefined());
  fireEvent.click(screen.getByRole("link", { name: "Switch rider" }));
  await screen.findByRole("heading", { name: "Jordan Rider" });
  await act(async () => rejectOld({ response: { status: 401 } }));
  expect(screen.queryByRole("link", { name: "Sign in again" })?.getAttribute("href")).toBe("/login");
  expect(screen.queryByRole("heading", { name: "Jordan Rider" })).not.toBeInTheDocument();
});

test.each([
  ["placing", "Placing", "Not applicable"],
  ["score", "Score", "Unknown"],
  ["faults", "Faults", "0"],
  ["class_size", "Class size", undefined],
])("FF-16-R009 a single history record shows the server's marked or recorded %s and omits an unmarked missing value",
  async (_field, title, displayed) => {
    replies[root + "/history"] = { ...history, pieces: [{
      ...second, values: { outcome: "eliminated", placing: null, score: null, faults: 0, class_size: null },
      not_applicable: ["placing"], unknown: ["score"],
    }] };
    show();
    const choice = await screen.findByRole("checkbox", { name: "County Show · 2026-11-10" });
    const record = within(choice.closest("li"));
    const term = record.queryByText(title + " ·", { selector: "dt" });
    if (displayed === undefined) expect(term).toBeNull();
    else expect(term?.nextElementSibling?.textContent).toBe(displayed);
    expect(screen.getByRole("button", { name: "Compare selected records" })).toBeDisabled();
  });

test.each([
  ["recorded zero", { values: { trainer_rating: 0 } }, "0"],
  ["missing", { values: {}, unknown: ["trainer_rating"] }, "Unknown"],
  ["withheld", { values: {}, withheld: ["trainer_rating"] }, "Not shown to you"],
  ["conflicting value", { values: { trainer_rating: 99 }, unknown: ["trainer_rating"],
    not_applicable: ["trainer_rating"], withheld: ["trainer_rating"] }, "Not shown to you"],
])("FF-16-R009 lesson rating %s is consistent in the history list and comparison", async (_state, detail, expected) => {
  const lessons = [first, second].map((piece, index) => ({
    ...piece, key: "lesson:" + index, kind: "lesson_completed_by_trainer", discipline: null,
    source: { kind: "trainer_record" }, not_applicable: [], ...detail,
  }));
  replies[root + "/history"] = { ...history, pieces: lessons };
  replies[root + "/history/compare"] = { ...comparison, groups: [
    { discipline: "Not recorded", kind: lessons[0].kind, fields: ["trainer_rating"], pieces: lessons },
  ] };
  show();
  const checkbox = await screen.findByRole("checkbox", { name: /Fall Classic/ });
  expect(within(checkbox.closest("li")).getByRole("definition")).toHaveTextContent(expected);
  await compareTwo();
  const table = await screen.findByRole("table", { name: /Completed lesson/ });
  const row = within(table).getByRole("rowheader", { name: "Trainer rating" }).closest("tr");
  expect(within(row).getAllByRole("cell").map(cell => cell.textContent)).toEqual([expected, expected]);
  expect(screen.queryByText("99")).not.toBeInTheDocument();
});

test.each(["history", "comparison"])("FF-16-R009 rejects malformed withholding in the %s response", async (part) => {
  const malformed = { ...first, kind: "lesson_completed_by_trainer", values: { trainer_rating: 99 },
    withheld: "trainer_rating" };
  if (part === "history") replies[root + "/history"] = { ...history, pieces: [malformed] };
  else replies[root + "/history/compare"] = { ...comparison, groups: [
    { discipline: "Not recorded", kind: malformed.kind, fields: ["trainer_rating"], pieces: [malformed, second] },
  ] };
  show();
  if (part === "comparison") await compareTwo();
  expect(await screen.findByRole("alert")).toHaveTextContent(/could not be loaded/i);
  expect(screen.queryByText("99")).not.toBeInTheDocument();
});

test("FF-16-R009 historical lesson payloads without visibility markers retain their returned fields", async () => {
  const lessons = [first, second].map((piece, index) => ({
    ...piece, key: "lesson:" + index, kind: "lesson_completed_by_trainer", discipline: null,
    source: { kind: "trainer_record" }, values: {}, not_applicable: [],
  }));
  replies[root + "/history"] = { ...history, pieces: lessons };
  replies[root + "/history/compare"] = { ...comparison, groups: [
    { discipline: "Not recorded", kind: lessons[0].kind, fields: [], pieces: lessons },
  ] };
  show();
  await compareTwo();
  const table = await screen.findByRole("table", { name: /Completed lesson/ });
  expect(within(table).queryByRole("rowheader", { name: "Trainer rating" })).toBeNull();
  expect(screen.queryByText("Not shown to you")).toBeNull();
});
