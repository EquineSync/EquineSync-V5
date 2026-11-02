import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import RiderAssessments from "./RiderAssessments";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));

const RUBRIC = { rubric_version: "rider-rubric-2026-10-31-v2", achieved_rule: "A skill is Achieved when it is rated Secure on one assessment.",
  mastered_rule: "A skill is Mastered when it is rated Secure on two assessments on different days.",
  eventing_rule: "Eventing level N needs its phases.", disciplines: [
    { key: "jumping", label: "Jumping", levels: [1, 2, 3, 4, 5].map((level) => ({ level, criteria:
      level === 2 ? [{ index: 0, text: "Small grid (45 cm)" }, { index: 1, text: "Stays straight" }] : [{ index: 0, text: `L${level}` }] })) }] };
const VIEW = { rider_id: "r1", note: "Not a riding clearance.", capped: false,
  standing: [{ discipline: "jumping", level: 2, status: "not_yet", achieved: false, achieved_on: null, mastered_on: null, skills: [
    { index: 0, text: "Small grid (45 cm)", status: "achieved", achieved_on: "2026-10-28", mastered_on: null },
    { index: 1, text: "Stays straight", status: "not_yet", achieved_on: null, mastered_on: null }] }],
  assessments: [{ id: "a1", lineage_id: "a1", version: 1, current: true, discipline: "jumping", level: 2, date: "2026-10-28", height_cm: 45,
    assessor_name: "Taylor", criteria: [{ index: 0, text: "Small grid (45 cm)", rating: "secure", note: null },
      { index: 1, text: "Stays straight", rating: "developing", note: "Drifts" }] }] };

function serve({ rubric = RUBRIC, view = VIEW } = {}) {
  api.get.mockImplementation((url) => {
    if (url === "/rider-rubric") return rubric ? Promise.resolve({ data: rubric }) : Promise.reject({ response: { status: 404 } });
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Ada" }] });
    if (url === "/horses") return Promise.resolve({ data: [{ id: "h1", name: "Bay" }] });
    if (url === "/riders/r1/assessments") return view ? Promise.resolve({ data: view }) : Promise.reject({ response: { status: 403 } });
    return Promise.reject(new Error(url));
  });
}

beforeEach(() => { jest.clearAllMocks(); mockUser = { id: "t1", role: "trainer", barn_id: "barn" }; });

test("with the switch off the page says assessments are not available", async () => {
  serve({ rubric: null });
  render(<RiderAssessments />);
  expect(await screen.findByTestId("rider-assessments-unavailable")).toBeInTheDocument();
});

test("a trainer sees standing and records, and a rider they do not assess is said so", async () => {
  serve();
  render(<RiderAssessments />);
  await userEvent.selectOptions(await screen.findByTestId("assessment-rider"), "r1");
  // Founder, 1 Nov: no numbers. Progress shows "Not yet" until Achieved, never a count of secure days.
  const standing = await screen.findByTestId("standing-jumping-2");
  expect(standing).toHaveTextContent(/^Jumping level 2: Not yet$/);
  expect(standing.textContent).not.toMatch(/secure day|\bof \d/i);  // the level number stays; no count of days
  // Founder C33 (2 Nov): each skill shows Achieved (one Secure assessment), Mastered (a second day) or Not yet.
  expect(screen.getByTestId("skill-jumping-2-0")).toHaveTextContent(/^Small grid \(45 cm\): Achieved, /);
  expect(screen.getByTestId("skill-jumping-2-1")).toHaveTextContent(/^Stays straight: Not yet$/);
  expect(screen.getByText(/Stays straight: Developing\. Drifts/)).toBeInTheDocument();
  serve({ view: null });
  await userEvent.selectOptions(screen.getByTestId("assessment-rider"), "");
  await userEvent.selectOptions(screen.getByTestId("assessment-rider"), "r1");
  expect(await screen.findByText("You do not assess this rider.")).toBeInTheDocument();
});

test("a mastered level says so, and an Eventing level names the phases short of the next status", async () => {
  serve({ view: { ...VIEW, standing: [
    { discipline: "jumping", level: 2, status: "mastered", achieved: true, achieved_on: "2026-10-27", mastered_on: "2026-10-29", skills: [] },
    { discipline: "eventing", level: 2, status: "achieved", achieved: true, achieved_on: "2026-10-28", mastered_on: null, skills: [],
      phases_not_yet_achieved: [], phases_not_yet_mastered: ["dressage", "cross_country"] },
    { discipline: "eventing", level: 3, status: "not_yet", achieved: false, achieved_on: null, mastered_on: null, skills: [],
      phases_not_yet_achieved: ["jumping"], phases_not_yet_mastered: ["jumping", "dressage"] }] } });
  render(<RiderAssessments />);
  await userEvent.selectOptions(await screen.findByTestId("assessment-rider"), "r1");
  expect(await screen.findByTestId("standing-jumping-2")).toHaveTextContent(/^Jumping level 2: Mastered, [^·]+$/);
  expect(screen.getByTestId("standing-eventing-2")).toHaveTextContent(/: Achieved, .* · to master, needs Dressage, Cross-country$/);
  expect(screen.getByTestId("standing-eventing-3")).toHaveTextContent(/^Eventing level 3: Not yet · to achieve, needs Jumping$/);
  expect(screen.getByText(/Mastered when it is rated Secure on two assessments/)).toBeInTheDocument();
});

test("a level with a height names it, so a height change that starts it over is plain", async () => {
  serve({ rubric: { ...RUBRIC, height_rule: "Changing the height starts that level's skills over." },
    view: { ...VIEW, standing: [{ discipline: "jumping", level: 2, height_cm: 50, status: "not_yet", achieved: false,
      achieved_on: null, mastered_on: null, skills: [] }] } });
  render(<RiderAssessments />);
  await userEvent.selectOptions(await screen.findByTestId("assessment-rider"), "r1");
  expect(await screen.findByTestId("standing-jumping-2")).toHaveTextContent(/^Jumping level 2 at 50 cm: Not yet$/);
  expect(screen.getByText(/Changing the height starts that level's skills over\./)).toBeInTheDocument();
});

test("signing rates every criterion, and a resend after a failure is the same request", async () => {
  serve();
  api.post.mockRejectedValueOnce({ response: { status: 503, data: { detail: "Try again" } } }).mockResolvedValueOnce({ data: { id: "a2" } });
  render(<RiderAssessments />);
  await userEvent.selectOptions(await screen.findByTestId("assessment-rider"), "r1");
  await screen.findByTestId("standing-jumping-2");
  await userEvent.selectOptions(screen.getByTestId("assessment-discipline"), "jumping");
  await userEvent.selectOptions(screen.getByTestId("assessment-level"), "2");
  await userEvent.selectOptions(screen.getByTestId("assessment-horse"), "h1");
  const sign = screen.getByRole("button", { name: "Sign assessment" });
  expect(sign).toBeDisabled();  // not every criterion rated yet
  for (const radio of screen.getAllByRole("radio", { name: "Secure" })) await userEvent.click(radio);
  await userEvent.click(sign);
  expect(await screen.findByText("Try again")).toBeInTheDocument();
  await userEvent.click(sign);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map((call) => call[1]);
  expect(second.request_id).toBe(first.request_id);
  expect(second).toMatchObject({ discipline: "jumping", level: 2, horse_id: "h1",
    ratings: [{ index: 0, rating: "secure" }, { index: 1, rating: "secure" }] });
  expect(api.post.mock.calls[0][0]).toBe("/riders/r1/assessments");
});

test("a correction names the version it corrects and needs a reason", async () => {
  serve();
  api.post.mockResolvedValue({ data: { id: "a1v2" } });
  render(<RiderAssessments />);
  await userEvent.selectOptions(await screen.findByTestId("assessment-rider"), "r1");
  await userEvent.click(await screen.findByRole("button", { name: "Correct" }));
  const save = screen.getByRole("button", { name: "Save correction" });
  expect(save).toBeDisabled();
  await userEvent.type(screen.getByTestId("correction-reason"), "Recheck");
  await userEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][0]).toBe("/rider-assessments/a1/corrections");
  expect(api.post.mock.calls[0][1]).toMatchObject({ version: 1, reason: "Recheck",
    ratings: [{ index: 0, rating: "secure" }, { index: 1, rating: "developing", note: "Drifts" }] });
});

test("switching riders mid-load never shows the earlier rider", async () => {
  let releaseFirst;
  serve();
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url) => {
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Ada" }, { id: "r2", full_name: "Bea" }] });
    if (url === "/riders/r1/assessments") return new Promise((resolve) => { releaseFirst = () => resolve({ data: VIEW }); });
    if (url === "/riders/r2/assessments") return Promise.resolve({ data: { ...VIEW, rider_id: "r2", standing: [], assessments: [] } });
    return base(url);
  });
  render(<RiderAssessments />);
  const pick = await screen.findByTestId("assessment-rider");
  await userEvent.selectOptions(pick, "r1");
  await userEvent.selectOptions(pick, "r2");
  expect(await screen.findByText("Nothing assessed yet.")).toBeInTheDocument();
  await act(async () => { releaseFirst(); });
  expect(screen.queryByTestId("standing-jumping-2")).not.toBeInTheDocument();  // r1's late answer is dropped
  expect(screen.getByText("Nothing assessed yet.")).toBeInTheDocument();
});

test("the sign and correction forms keep their own ratings, and Signed. survives the reload", async () => {
  let reloads = 0, releaseReload;
  serve();
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url) => {
    if (url === "/riders/r1/assessments" && reloads++ > 0) return new Promise((resolve) => { releaseReload = () => resolve({ data: VIEW }); });
    return base(url);
  });
  api.post.mockResolvedValue({ data: { id: "a2" } });
  render(<RiderAssessments />);
  await userEvent.selectOptions(await screen.findByTestId("assessment-rider"), "r1");
  await screen.findByTestId("standing-jumping-2");
  await userEvent.selectOptions(screen.getByTestId("assessment-discipline"), "jumping");
  await userEvent.selectOptions(screen.getByTestId("assessment-level"), "2");
  for (const radio of screen.getAllByRole("radio", { name: "Secure" })) await userEvent.click(radio);  // both criteria Secure
  await userEvent.click(screen.getByRole("button", { name: "Correct" }));
  const secure = screen.getAllByRole("radio", { name: "Secure" }), developing = screen.getAllByRole("radio", { name: "Developing" });
  expect(secure[1]).toBeChecked();  // the sign form's second criterion stays Secure
  expect(developing[developing.length - 1]).toBeChecked();  // while the correction shows its record's Developing for the same criterion
  // Same-named radios outside a <form> are one group, so the two forms must never share a name.
  const names = (radios) => new Set(radios.map((r) => r.getAttribute("name")));
  const signNames = names(secure.slice(0, 2)), correctionNames = names(secure.slice(2));
  expect([...signNames].filter((n) => correctionNames.has(n))).toEqual([]);
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await userEvent.selectOptions(screen.getByTestId("assessment-horse"), "h1");
  await userEvent.click(screen.getByRole("button", { name: "Sign assessment" }));
  expect(await screen.findByText("Signed.")).toBeInTheDocument();
  expect(screen.getByTestId("standing-jumping-2")).toBeInTheDocument();  // the reload is still out, and the view stays
  await act(async () => { releaseReload(); });
  expect(screen.getByText("Signed.")).toBeInTheDocument();
});

test("a save that finishes after switching riders never brings the earlier rider back", async () => {
  let finishSave;
  serve();
  const base = api.get.getMockImplementation();
  api.get.mockImplementation((url) => {
    if (url === "/riders") return Promise.resolve({ data: [{ id: "r1", full_name: "Ada" }, { id: "r2", full_name: "Bea" }] });
    if (url === "/riders/r2/assessments") return Promise.resolve({ data: { ...VIEW, rider_id: "r2", standing: [], assessments: [] } });
    return base(url);
  });
  api.post.mockImplementation(() => new Promise((resolve) => { finishSave = () => resolve({ data: { id: "a2" } }); }));
  render(<RiderAssessments />);
  const pick = await screen.findByTestId("assessment-rider");
  await userEvent.selectOptions(pick, "r1");
  await screen.findByTestId("standing-jumping-2");
  await userEvent.selectOptions(screen.getByTestId("assessment-discipline"), "jumping");
  await userEvent.selectOptions(screen.getByTestId("assessment-level"), "2");
  await userEvent.selectOptions(screen.getByTestId("assessment-horse"), "h1");
  for (const radio of screen.getAllByRole("radio", { name: "Secure" })) await userEvent.click(radio);
  await userEvent.click(screen.getByRole("button", { name: "Sign assessment" }));
  await userEvent.selectOptions(pick, "r2");
  expect(await screen.findByText("Nothing assessed yet.")).toBeInTheDocument();
  await act(async () => { finishSave(); });
  expect(screen.queryByTestId("standing-jumping-2")).not.toBeInTheDocument();
  expect(screen.getByText("Nothing assessed yet.")).toBeInTheDocument();
});

test("a correction refused because the record changed says so and shows the current record", async () => {
  serve();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "assessment_changed", message: "Changed" } } } });
  render(<RiderAssessments />);
  await userEvent.selectOptions(await screen.findByTestId("assessment-rider"), "r1");
  await userEvent.click(await screen.findByRole("button", { name: "Correct" }));
  await userEvent.type(screen.getByTestId("correction-reason"), "Recheck");
  await userEvent.click(screen.getByRole("button", { name: "Save correction" }));
  expect(await screen.findByText(/corrected meanwhile/)).toBeInTheDocument();
  expect(screen.queryByTestId("correction-reason")).not.toBeInTheDocument();
});

