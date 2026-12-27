// FF-13-R001 C3: Enroll in Program on the horse's Training tab, mounted in TrainingEnrollmentsPanel as HorseProfile
// mounts it (with the signed-in user). The route's answers and the bodies it took come from
// pages/__fixtures__/training_enroll_routes.json, which backend/tests/test_training_enroll_screen_contract.py records.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

import { api } from "../../lib/api";
import TrainingEnrollmentsPanel from "../../components/TrainingEnrollmentsPanel";
import routes from "../../pages/__fixtures__/training_enroll_routes.json";

const { responses, sent } = routes;
const NOTE = "Enrollment is not ownership. Nothing here charges or changes a fee.";
const REQUEST_ID = /^tp-[A-Za-z0-9_-]{6,124}$/;
const LOST = "We couldn't confirm the enrollment was proposed. Check Again sends the same request, and the server won't apply it twice.";
const trainer = { id: "trainer_tp", role: "trainer" };
const manager = { id: "manager_tp", role: "barn_manager" };
const answer = (status, detail = "No.") => Object.assign(new Error("refused"), { response: { status, data: { detail } } });

let horseItems; let programsNow;
const serve = ({ programs = responses.programs, list = [] } = {}) => {
  horseItems = list; programsNow = programs;
  api.get.mockImplementation((url) => {
    if (url === "/horses/h1/training-enrollments") return Promise.resolve({ data: { horse_id: "h1", items: horseItems, note: NOTE } });
    if (url === "/training-programs") return programsNow instanceof Error ? Promise.reject(programsNow) : Promise.resolve({ data: programsNow });
    return Promise.reject(new Error(`unexpected read ${url}`));
  });
};
const reads = (url) => api.get.mock.calls.filter(([u]) => u === url).length;
const programReads = () => reads("/training-programs");
const panel = (user) => render(<TrainingEnrollmentsPanel horseId="h1" user={user} />);
const press = (name) => fireEvent.click(screen.getByRole("button", { name }));
const openForm = async (user, options) => {
  serve(options);
  panel(user);
  fireEvent.click(await screen.findByRole("button", { name: "Enroll in Program" }));
  return screen.findByTestId("training-enroll-program");
};
const fill = (body) => {
  fireEvent.change(screen.getByTestId("training-enroll-program"), { target: { value: body.program_id } });
  fireEvent.change(screen.getByTestId("training-enroll-from"), { target: { value: body.effective_from } });
  fireEvent.change(screen.getByTestId("training-enroll-to"), { target: { value: body.effective_to || "" } });
};
const bodyOf = (call) => { const { request_id: id, ...body } = api.post.mock.calls[call][1]; return [id, body]; };

beforeEach(() => { api.get.mockReset(); api.post.mockReset(); });

describe("who is offered Enroll in Program", () => {
  test.each([
    ["the owner's care ledger, which passes no user", null],
    ["a horse owner", { id: "owner_tp", role: "horse_owner" }],
    // A delegate drafts programs but can't propose an enrollment (core/training_programs._require_program_actor).
    ["a groom holding training:write by delegation", { id: "groom_tp", role: "groom", delegated_capabilities: ["training:write"] }],
  ])("not %s, and no program list is read", async (_, user) => {
    serve();
    panel(user);
    expect(await screen.findByTestId("training-enrollments-panel")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Enroll in Program" })).not.toBeInTheDocument();
    expect(programReads()).toBe(0);
  });

  test.each([["a trainer", trainer], ["a barn manager", manager]])(
    "%s is, and the programs are read only when the form opens", async (_, user) => {
      serve();
      panel(user);
      fireEvent.click(await screen.findByRole("button", { name: "Enroll in Program" }));
      expect(await screen.findByTestId("training-enroll-program")).toBeInTheDocument();
      expect(programReads()).toBe(1);
    });

  test("before the form opens, the horse page reads no program list", async () => {
    serve();
    panel(trainer);
    expect(await screen.findByRole("button", { name: "Enroll in Program" })).toBeInTheDocument();
    expect(programReads()).toBe(0);
  });
});

describe("proposing an enrollment", () => {
  test("a trainer picks a published program, reads its terms, and proposes it: the body the route took, then the list shows it", async () => {
    const select = await openForm(trainer);
    // Only published programs are offered: the archived one is not.
    expect(within(select).getAllByRole("option").map((o) => o.textContent))
      .toEqual(["Choose a program", "Five-day flat program · Terms version 1"]);
    fill(sent.enroll);
    expect(within(screen.getByTestId("training-enroll-terms")).getByText("Dressage")).toBeInTheDocument();
    api.post.mockImplementation(async () => { horseItems = responses.horse_list.items; return { data: responses.enroll }; });
    press("Propose Enrollment");
    expect(await screen.findByTestId("training-enroll-done"))
      .toHaveTextContent("Enrollment proposed. It runs once the owner side accepts its terms.");
    expect(api.post.mock.calls[0][0]).toBe("/training-enrollments");
    const [id, body] = bodyOf(0);
    expect(id).toMatch(REQUEST_ID);
    expect(body).toEqual(sent.enroll);
    expect(await screen.findByTestId(`training-enrollment-${responses.enroll.id}`)).toHaveTextContent("waiting for the owner");
    expect(screen.queryByTestId("training-enroll-form")).not.toBeInTheDocument();
  });

  test("management picks from the barn's programs and gives a last day: the body the route took", async () => {
    await openForm(manager, { programs: responses.manager_programs });
    fill(sent.manager_enroll);
    api.post.mockResolvedValueOnce({ data: responses.manager_enroll });
    press("Propose Enrollment");
    expect(await screen.findByTestId("training-enroll-done")).toBeInTheDocument();
    expect(bodyOf(0)[1]).toEqual(sent.manager_enroll);
  });

  test.each([
    ["no answer", new Error("Network Error")],
    ["a 500", answer(500)],
    ["a 408", answer(408)],
    ["a 429", answer(429)],
    // A lapsed sign-in says nothing about an earlier send of the same request, which may have landed.
    ["a 401", answer(401)],
  ])("after %s the fields stay as sent, and Check Again sends the same request, request id included", async (_, lost) => {
    await openForm(trainer);
    fill(sent.enroll);
    api.post.mockRejectedValueOnce(lost).mockResolvedValueOnce({ data: responses.enroll });
    press("Propose Enrollment");
    expect(await screen.findByText(LOST)).toBeInTheDocument();
    expect(screen.getByTestId("training-enroll-program")).toBeDisabled();
    expect(screen.getByTestId("training-enroll-from")).toBeDisabled();
    press("Check Again");
    expect(await screen.findByTestId("training-enroll-done")).toBeInTheDocument();
    expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
  });

  test("Cancel after an unclear answer reads the horse's list again, which shows whether it landed", async () => {
    await openForm(trainer);
    fill(sent.enroll);
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    press("Propose Enrollment");
    await screen.findByText(LOST);
    const before = reads("/horses/h1/training-enrollments");
    horseItems = responses.horse_list.items;
    press("Cancel");
    expect(await screen.findByTestId(`training-enrollment-${responses.enroll.id}`)).toBeInTheDocument();
    expect(reads("/horses/h1/training-enrollments")).toBe(before + 1);
    expect(screen.getByRole("button", { name: "Enroll in Program" })).toBeInTheDocument();
  });

  test("changed terms are refused in the server's words; the programs are read again and the next try is a new request on the new terms", async () => {
    await openForm(trainer);
    fill(sent.enroll);
    api.post.mockImplementationOnce(async () => {
      programsNow = responses.programs_after;
      throw answer(409, responses.terms_changed.detail);
    }).mockResolvedValueOnce({ data: responses.enroll });
    press("Propose Enrollment");
    expect(await screen.findByText(responses.terms_changed.detail.message)).toBeInTheDocument();
    await waitFor(() => expect(programReads()).toBe(2));
    expect(await screen.findByRole("option", { name: "Five-day flat program · Terms version 2" })).toBeInTheDocument();
    expect(screen.getByTestId("training-enroll-program")).not.toBeDisabled();
    press("Propose Enrollment");
    await screen.findByTestId("training-enroll-done");
    const [first] = bodyOf(0); const [second, body] = bodyOf(1);
    expect(second).not.toBe(first);
    expect(body).toEqual({ ...sent.enroll, terms_version: 2 });
  });

  test.each([
    ["overlapping dates", "overlap"],
    ["an archived program", "archived"],
    ["an end before the start", "bad_dates"],
    ["someone without training:write", "refused"],
  ])("%s is refused in the server's words, the form is free, and the next try is a new request", async (_, key) => {
    await openForm(trainer);
    fill(sent.enroll);
    const { status, detail } = responses[key];
    api.post.mockRejectedValueOnce(answer(status, detail)).mockResolvedValueOnce({ data: responses.enroll });
    press("Propose Enrollment");
    expect(await screen.findByText(typeof detail === "string" ? detail : detail.message)).toBeInTheDocument();
    expect(screen.getByTestId("training-enroll-program")).not.toBeDisabled();
    press("Propose Enrollment");
    await screen.findByTestId("training-enroll-done");
    expect(bodyOf(1)[0]).not.toBe(bodyOf(0)[0]);
  });
});

describe("what the form checks and shows", () => {
  test("nothing is sent without a program, or with the last day before the first", async () => {
    await openForm(trainer);
    press("Propose Enrollment");
    expect(await screen.findByText("Choose a program.")).toBeInTheDocument();
    fill({ ...sent.enroll, effective_to: "2026-11-01" });
    press("Propose Enrollment");
    expect(await screen.findByText("The last day can't be before the first.")).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("with no published program there is nothing to propose", async () => {
    serve({ programs: { items: responses.programs.items.filter((p) => p.status !== "active") } });
    panel(trainer);
    fireEvent.click(await screen.findByRole("button", { name: "Enroll in Program" }));
    expect(await screen.findByText("No published programs to choose from yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Propose Enrollment" })).not.toBeInTheDocument();
  });

  test("a failed read of the programs says so, and Try Again reads them again", async () => {
    serve({ programs: new Error("Network Error") });
    panel(trainer);
    fireEvent.click(await screen.findByRole("button", { name: "Enroll in Program" }));
    expect(await screen.findByText(/Could not load training programs\./)).toBeInTheDocument();
    programsNow = responses.programs;
    press("Try Again");
    expect(await screen.findByTestId("training-enroll-program")).toBeInTheDocument();
    expect(programReads()).toBe(2);
  });
});
