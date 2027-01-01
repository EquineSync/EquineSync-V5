import React from "react";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import MyLessons from "./MyLessons";
import { api } from "../lib/api";
import { GUARDIAN_NAVIGATION, RIDER_NAVIGATION, OWNER_NAVIGATION, INDIVIDUAL_OWNER_NAVIGATION } from "../lib/roleNavigation";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), delete: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
const data = { riders: [{ id: "rider", name: "My rider" }], lessons: [{ id: "lesson", rider_id: "rider", start_time: "2026-11-02T17:00:00-06:00", duration_min: 45, status: "scheduled", trainer_name: "Taylor" }], allowances: [
  { id: "package", rider_id: "rider", kind: "package_credits", label: "Ten lessons", total: 10, remaining: 7 },
  { id: "contract", rider_id: "rider", kind: "contract_allowance", label: "Weekly program", count: 2, unit: "private lessons", period: "weekly" },
] };
const view = () => <MemoryRouter initialEntries={["/my-lessons"]}><Routes><Route path="/my-lessons" element={<MyLessons />} /></Routes></MemoryRouter>;
const pageRead = jest.fn();
const consentList = "/my-practice-photo-consents";
beforeEach(() => {
  jest.clearAllMocks();
  pageRead.mockReset();
  api.get.mockImplementation((url, config) => url === consentList ? Promise.resolve({ data: [] }) : pageRead(url, config));
  mockUser = { id: "minor", barn_id: "barn-a", role: "rider", minor_status: "minor_13_to_17" }; });

test.each(["rider", "parent", "horse_owner"])("%s normal navigation reaches actual own schedule and nonfinancial allowances", async (role) => {
  mockUser.role = role;
  const nav = role === "rider" ? RIDER_NAVIGATION : role === "horse_owner" ? OWNER_NAVIGATION : GUARDIAN_NAVIGATION;
  const names = role === "rider" ? ["Schedule", "Lessons"] : role === "horse_owner" ? ["My Lessons"] : ["Rider Overview", "Schedule"];
  for (const name of names) expect(nav.flatMap((g) => g.items).find((i) => i.label === name).to).toBe("/my-lessons");
  pageRead.mockResolvedValue({ data: { ...data, price_cents: 999999, payer_user_id: "SECRET-PAYER", provider_id: "SECRET-PROVIDER" } });
  render(view());
  expect(await screen.findByRole("heading", { name: "My rider" })).toBeInTheDocument();
  expect(screen.getByText("Package credits: 7 remaining of 10.")).toBeInTheDocument();
  expect(screen.getByText("Contract allowance: 2 private lessons per week.")).toBeInTheDocument();
  expect(screen.getByText(/remaining balance is not calculated/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "My Lessons" })).toHaveAttribute("href", "/my-lessons");
  expect(screen.queryByText(/SECRET|999999/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /pay|buy|book|complete/i })).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/my-lessons", { _expectedUser: "minor", _expectedBarn: "barn-a" });
});

test("Cancel lesson shows only for a rider the server says this person may cancel for", async () => {
  mockUser = { id: "adult", barn_id: "barn-a", role: "parent", minor_status: "adult" };
  const future = new Date(Date.now() + 72 * 60 * 60 * 1000).toISOString();
  const lessons = [{ id: "lesson", rider_id: "rider", start_time: future, status: "scheduled" }];
  pageRead.mockResolvedValue({ data: { ...data, lessons, cancellable_rider_ids: ["rider"] } });
  const { unmount } = render(view());
  expect(await screen.findByRole("button", { name: "Cancel lesson" })).toBeInTheDocument();
  unmount();
  pageRead.mockResolvedValue({ data: { ...data, lessons, cancellable_rider_ids: ["someone else"] } });
  const other = render(view());
  await screen.findByRole("heading", { name: "My rider" });
  expect(screen.queryByRole("button", { name: "Cancel lesson" })).not.toBeInTheDocument();
  other.unmount();
  pageRead.mockResolvedValue({ data: { ...data, lessons } });
  const off = render(view());
  await screen.findByRole("heading", { name: "My rider" });
  expect(screen.queryByRole("button", { name: "Cancel lesson" })).not.toBeInTheDocument();
  off.unmount();
});

test("Ask to Move It shows only for a rider the server says this person may move lessons for (FF-15-R008 A2a)", async () => {
  mockUser = { id: "adult", barn_id: "barn-a", role: "parent", minor_status: "adult" };
  const future = new Date(Date.now() + 72 * 60 * 60 * 1000).toISOString();
  const lessons = [{ id: "lesson", rider_id: "rider", start_time: future, status: "scheduled" }];
  pageRead.mockResolvedValue({ data: { ...data, lessons, cancellable_rider_ids: ["rider"], movable_rider_ids: ["rider"] } });
  const { unmount } = render(view());
  expect(await screen.findByRole("button", { name: "Ask to Move It" })).toBeInTheDocument();
  unmount();
  pageRead.mockResolvedValue({ data: { ...data, lessons, cancellable_rider_ids: ["rider"], movable_rider_ids: ["someone else"] } });
  const other = render(view());
  expect(await screen.findByRole("button", { name: "Cancel lesson" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Ask to Move It" })).not.toBeInTheDocument();
  other.unmount();
  pageRead.mockResolvedValue({ data: { ...data, lessons, cancellable_rider_ids: ["rider"] } });  // the switch is off
  const off = render(view());
  expect(await screen.findByRole("button", { name: "Cancel lesson" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Ask to Move It" })).not.toBeInTheDocument();
  off.unmount();
});

test("a late cancel reads as one on the schedule, and the page is as it was while the switch is off", async () => {
  const lessons = [{ id: "lesson", rider_id: "rider", start_time: "2026-01-02T15:00:00+00:00", status: "cancelled", outcome: { attendance: "late_cancel" } }];
  pageRead.mockResolvedValue({ data: { ...data, lessons, cancellable_rider_ids: [] } });
  const { unmount } = render(view());
  expect(await screen.findByText("Late cancel")).toBeInTheDocument();
  unmount();
  pageRead.mockResolvedValue({ data: { ...data, lessons } });
  render(view());
  await screen.findByRole("heading", { name: "My rider" });
  expect(screen.queryByText("Late cancel")).not.toBeInTheDocument();
});

test("Find a lesson time shows only when the server says this person may ask", async () => {
  mockUser = { id: "adult", barn_id: "barn-a", role: "parent", minor_status: "adult" };
  pageRead.mockResolvedValue({ data: { ...data, lesson_requests_available: true } });
  const { unmount } = render(view());
  expect(await screen.findByRole("button", { name: "Find a lesson time" })).toBeInTheDocument();
  unmount();
  pageRead.mockResolvedValue({ data: { ...data, lesson_requests_available: false } });
  const off = render(view());
  await screen.findByRole("heading", { name: "My rider" });
  expect(screen.queryByRole("button", { name: "Find a lesson time" })).not.toBeInTheDocument();
  off.unmount();
});

test.each([["America/Chicago", /5:00\sPM CT/], ["America/New_York", /6:00\sPM ET/]])("a lesson reads on the barn's clock, zone named, in %s", async (zone, hour) => {
  pageRead.mockResolvedValue({ data: { ...data, barn_timezone: zone } });
  render(view());
  expect(await screen.findByText(hour)).toBeInTheDocument();
});

test("a package's expiry reads on the barn's clock, zone named, because it is a cutoff against lesson times", async () => {
  mockUser.role = "parent";
  pageRead.mockResolvedValue({ data: { ...data, barn_timezone: "America/New_York", allowances: [
    { id: "package:soon", rider_id: "rider", kind: "package_credits", label: "Ten lessons", total: 10, remaining: 7, expires_at: "2099-01-01T17:00:00+00:00", expired: false }] } });
  render(view());
  expect(await screen.findByTestId("my-lessons-expiry-package:soon")).toHaveTextContent(/12:00\sPM ET\.$/);
});

test("a lesson and its preparation show the same barn time", async () => {
  pageRead.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/preparation") ? { preparation: { lesson_id: "lesson", method: "recorded_lesson_checklist", available: true, read_only: true, source: {}, checklist: [], questions: [], message: "",
    facts: { rider_name: "Riley", start_time: data.lessons[0].start_time, duration_min: 45 } } } : { ...data, barn_timezone: "America/New_York" } }));
  render(view());
  await userEvent.click(await screen.findByRole("button", { name: "Prepare for Lesson" }));
  await screen.findByText("Riley");
  expect(screen.getAllByText(/6:00\sPM ET/)).toHaveLength(2);
});

test("account or facility change immediately hides former records and ignores delayed response", async () => {
  const replies = [];
  pageRead.mockImplementation(() => new Promise((resolve) => replies.push(resolve)));
  const { rerender } = render(view());
  mockUser = { ...mockUser, id: "other", barn_id: "barn-b" };
  rerender(view());
  expect(pageRead).toHaveBeenCalledTimes(2);
  await act(async () => replies[0]({ data }));
  expect(screen.queryByRole("heading", { name: "My rider" })).not.toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Loading");
  await act(async () => replies[1]({ data: { riders: [], lessons: [], allowances: [] } }));
  expect(screen.getByRole("status")).toHaveTextContent("No rider profile");
});

test("refresh revocation removes old information and earlier request cannot replace newest result", async () => {
  const replies = [];
  pageRead.mockResolvedValueOnce({ data }).mockImplementation(() => new Promise((resolve) => replies.push(resolve)));
  render(view());
  expect(await screen.findByRole("heading", { name: "My rider" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Refresh lessons" }));
  expect(screen.queryByRole("heading", { name: "My rider" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Refresh lessons" }));
  await act(async () => replies[1]({ data: { riders: [], lessons: [], allowances: [] } }));
  await act(async () => replies[0]({ data }));
  expect(screen.getByRole("status")).toHaveTextContent("No rider profile");
  expect(screen.queryByRole("heading", { name: "My rider" })).not.toBeInTheDocument();
});

test("failed read is unavailable with retry, never a zero-lesson or zero-credit claim", async () => {
  pageRead.mockRejectedValueOnce(new Error("network down")).mockResolvedValueOnce({ data });
  render(view());
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  expect(screen.queryByText(/No rider profile|0 remaining|No lessons are/)).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Refresh lessons" }));
  expect(await screen.findByRole("heading", { name: "My rider" })).toBeInTheDocument();
});

test("staff visiting direct own-lesson route get no family read", () => {
  mockUser.role = "barn_manager";
  render(view());
  expect(screen.getByRole("status")).toHaveTextContent("unavailable");
  expect(api.get).not.toHaveBeenCalled();
});


test("individual horse owners can discover their permitted lesson view without staff routes", () => {
  const items = INDIVIDUAL_OWNER_NAVIGATION.flatMap((group) => group.items);
  expect(items.find((item) => item.label === "My Lessons").to).toBe("/my-lessons");
  expect(items.some((item) => ["/lessons", "/riders"].includes(item.to))).toBe(false);
});

test("an expiring package says when its credits expire, and an expired one says which lessons it still covers", async () => {
  mockUser.role = "parent";
  pageRead.mockResolvedValue({ data: { ...data, allowances: [
    { id: "package:soon", rider_id: "rider", kind: "package_credits", label: "Ten lessons", total: 10, remaining: 7, expires_at: "2099-01-01T12:00:00+00:00", expired: false },
    { id: "package:gone", rider_id: "rider", kind: "package_credits", label: "Five lessons", total: 5, remaining: 2, expires_at: "2026-01-01T12:00:00+00:00", expired: true },
    { id: "package:never", rider_id: "rider", kind: "package_credits", label: "Old block", total: 3, remaining: 3, expires_at: null, expired: false },
    { id: "package:broken", rider_id: "rider", kind: "package_credits", label: "Unreadable", total: 4, remaining: 4, expires_at: null, expired: true },
  ] } });
  render(view());
  expect(await screen.findByTestId("my-lessons-expiry-package:soon")).toHaveTextContent(/^These credits cover lessons that start before /);
  expect(screen.getByTestId("my-lessons-expiry-package:broken")).toHaveTextContent(/needs review/);  // covers nothing, so it must say so
  expect(screen.getByTestId("my-lessons-expiry-package:gone")).toHaveTextContent(/^Expired .*cover only lessons that started before then\.$/);
  expect(screen.queryByTestId("my-lessons-expiry-package:never")).not.toBeInTheDocument();
  expect(screen.getByText("Package credits: 2 remaining of 5.")).toBeInTheDocument();  // the balance stays shown
});

test("the practice list shows only where the server says practice is on, for each role that reaches this page", async () => {
  for (const role of ["rider", "parent", "horse_owner"]) {
    mockUser = { id: "adult", barn_id: "barn-a", role, minor_status: "adult" };
    pageRead.mockResolvedValue({ data });
    const off = render(view());
    await screen.findByRole("heading", { name: "My rider" });
    expect(screen.queryByRole("heading", { name: "Practice List" })).not.toBeInTheDocument();
    off.unmount();
    pageRead.mockResolvedValue({ data: { ...data, practice_available: true } });
    const on = render(view());
    expect(await screen.findByRole("heading", { name: "Practice List" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open Practice List" })).toBeInTheDocument();
    on.unmount();
  }
});

test("shows the current contract balance in lesson units and dates on the barn clock", async () => {
  pageRead.mockResolvedValue({ data: { ...data, allowances: [{
    ...data.allowances[1], current_period: { start: "2026-03-01", end: "2026-03-31",
      zone: "America/Chicago", total_quarters: 8, used_quarters: 2, remaining_quarters: 6 },
  }] } });
  render(view());
  expect(await screen.findByText("0.5 used · 1.5 remaining of 2 private lessons")).toBeVisible();
  expect(screen.getByText("2026-03-01 through 2026-03-31 (America/Chicago)")).toBeVisible();
});

test.each([false, true])("fresh visit can withdraw an outstanding photo without practice access (practice flag %s)", async practiceOn => {
  mockUser = { id: "grantor", barn_id: "barn-a", role: "parent" };
  const consent = "a".repeat(64);
  let outstanding = [{ consent_id: consent, granted_at: "2026-11-02T12:30:00Z" }];
  api.get.mockImplementation(async path => {
    if (path === "/my-lessons") return { data: { riders: [], lessons: [], allowances: [], practice_available: practiceOn } };
    if (path === "/my-practice-photo-consents") return { data: outstanding };
    throw Error("Unexpected private read");
  });
  api.delete.mockImplementation(async () => { outstanding = []; return { status: 204 }; });
  render(view());
  await screen.findByText(/No rider profile is currently linked/);
  expect(api.get).toHaveBeenCalledWith(consentList, { _expectedUser: "grantor", _expectedBarn: "barn-a" });
  await userEvent.click(await screen.findByRole("button", { name: /Withdraw photo consent/i }));
  expect(api.delete).toHaveBeenCalledWith("/practice-media/" + consent, { _expectedUser: "grantor", _expectedBarn: "barn-a" });
  expect(await screen.findByText("No outstanding practice photo consents to withdraw here.")).toBeInTheDocument();
  expect(screen.getByText("Photo consent withdrawn.")).toBeVisible();
  expect(screen.queryByRole("button", { name: /download private photo/i })).toBeNull();
});

test("fresh My Lessons stays dormant during discovery and ignores a prior barn's late consent", async () => {
  mockUser = { id: "guardian", role: "parent", barn_id: "barn-a" };
  const replies = [];
  api.get.mockImplementation((url) => url === consentList ? new Promise(resolve => replies.push(resolve))
    : Promise.resolve({ data: { riders: [], lessons: [], allowances: [], practice_available: false } }));
  const { rerender } = render(view());
  const section = () => screen.queryByRole("region", { name: "Practice photo consents" });
  expect(section()).toBeNull();
  mockUser = { ...mockUser, barn_id: "barn-b" };
  rerender(view());
  expect(api.get).toHaveBeenCalledWith(consentList, { _expectedUser: "guardian", _expectedBarn: "barn-b" });
  await act(async () => replies[1]({ data: [] }));
  await act(async () => replies[0]({ data: [{ consent_id: "f".repeat(64), granted_at: "2026-11-01T00:00:00Z" }] }));
  expect(section()).toBeNull();
  expect(screen.queryByText(/photo consent/i)).toBeNull();
});

test("guardian approves the exact proposed lesson time while the original stays booked until a fresh read", async () => {
  mockUser = { id: "guardian", barn_id: "barn-a", role: "parent", minor_status: "adult" };
  const original = { ...data.lessons[0], start_time: "2026-11-02T09:00:00-06:00" };
  const review = { lesson_id: original.id, version: "lesson-time-synthetic-v2",
    start_time: "2026-11-02T11:00:00-06:00", state: "pending" };
  const approved = { ...review, state: "approved" };
  const workspace = (start_time, guardian_time_review) => ({
    data: { ...data, barn_timezone: "America/Chicago", lessons: [{ ...original, start_time, guardian_time_review }] },
  });
  pageRead
    .mockResolvedValueOnce(workspace(original.start_time, review))
    .mockResolvedValueOnce(workspace(original.start_time, approved))
    .mockResolvedValueOnce(workspace(review.start_time, approved));
  let acknowledge;
  api.post.mockImplementationOnce(() => new Promise(resolve => { acknowledge = resolve; }));

  const user = userEvent.setup();
  render(view());
  const card = () => screen.getByRole("region", { name: "Guardian review of lesson time" });
  const booking = () => within(card().closest("li"));
  const approve = await screen.findByRole("button", { name: "Approve this lesson time" });
  expect(booking().getByText(/^Nov.*9:00\sAM CT$/)).toBeInTheDocument();
  expect(within(card()).getByText(/Proposed lesson time.*11:00\sAM CT/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();

  await user.click(approve);
  expect(approve).toBeDisabled();
  await user.click(approve);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/lessons/lesson/guardian-time-review",
    { version: review.version, start_time: review.start_time, confirm: true },
    { _expectedUser: "guardian", _expectedBarn: "barn-a" });
  expect(booking().getByText(/^Nov.*9:00\sAM CT$/)).toBeInTheDocument();

  await act(async () => acknowledge({ data: approved }));
  await screen.findByText(/Approved lesson time.*11:00\sAM CT/);
  expect(booking().getByText(/^Nov.*9:00\sAM CT$/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Approve this lesson time" })).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Refresh lessons" }));
  await screen.findByText(/Approved lesson time.*11:00\sAM CT/);
  expect(booking().getByText(/^Nov.*11:00\sAM CT$/)).toBeInTheDocument();
  expect(pageRead).toHaveBeenCalledTimes(3);
  expect(api.post).toHaveBeenCalledTimes(1);
});
