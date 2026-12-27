// FF-13-R001 C2: the program editor. The answers are the program routes' own, recorded by
// backend/tests/test_training_program_screen_contract.py, which also keeps each request body the routes took (less its
// request id); the page must build exactly those. Every write keeps its request id and body when the answer is unclear.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import { DAYS, dateLabel } from "../lib/trainingPrograms";
import TrainingPrograms from "./TrainingPrograms";
import routes from "./__fixtures__/training_program_routes.json";

const { responses, sent } = routes;
const PEOPLE = {
  trainer: { id: "trainer_tp", role: "trainer", barn_id: "barn_tp", full_name: "trainer_tp" },
  manager: { id: "manager_tp", role: "barn_manager", barn_id: "barn_tp", full_name: "manager_tp" },
  delegate: { id: "groom_tp", role: "groom", barn_id: "barn_tp", full_name: "groom_tp", delegated_capabilities: ["training:write"] },
};
const REQUEST_ID = /^tp-[A-Za-z0-9_-]{6,124}$/;
const without = ({ request_id, ...rest }) => rest;
const answer = (status, detail = "No.") => Object.assign(new Error("refused"), { response: { status, data: { detail } } });

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  activeBarn: { get: () => null },
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn() },
}));

function serve(list) {
  api.get.mockImplementation((url) => {
    if (url === "/training-programs") return list instanceof Error ? Promise.reject(list) : Promise.resolve({ data: list });
    if (url === "/staff-portal/staff-directory") return Promise.resolve({ data: responses.directory });
    if (url === "/delegations") return Promise.resolve({ data: responses.delegations });
    return Promise.reject(new Error("Unexpected read " + url));
  });
}

async function open(who, list) {
  mockUser = PEOPLE[who];
  serve(list);
  render(<MemoryRouter><TrainingPrograms /></MemoryRouter>);
  await screen.findByRole("heading", { name: "Training Programs" });
  await waitFor(() => expect(screen.queryByText("Loading training programs…")).not.toBeInTheDocument());
}

const set = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
function fill(terms) {
  set("Program name", terms.name);
  set("Discipline (optional)", terms.discipline || "");
  set("Sessions a week", String(terms.commitment.sessions_per_week));
  for (const [day, label] of DAYS) {
    const box = screen.getByRole("checkbox", { name: label });
    if (box.checked !== terms.commitment.days.includes(day)) fireEvent.click(box);
  }
  set("Written updates", terms.update_cadence);
  set("When a session is missed or cancelled", terms.exception_policy);
}
const card = (name) => screen.getByRole("heading", { name }).closest("li");
const press = (name, inside) => fireEvent.click((inside ? within(inside) : screen).getByRole("button", { name }));
const lastBody = (method) => api[method].mock.calls[api[method].mock.calls.length - 1][1];

beforeEach(() => {
  api.get.mockReset();
  api.post.mockReset();
  api.put.mockReset();
});

describe("a new program", () => {
  test("sends the terms as typed, with a fresh request id, and shows the program", async () => {
    await open("trainer", responses.list_empty);
    expect(screen.getByText("No programs yet.")).toBeInTheDocument();
    api.post.mockResolvedValue({ data: responses.create });
    press("New Program");
    expect(screen.queryByLabelText("Trainer")).not.toBeInTheDocument();    // a trainer offers their own programs
    fill(sent.create);
    press("Create Program");
    await screen.findByText("Program created.");
    const [url, body, config] = api.post.mock.calls[0];
    expect(url).toBe("/training-programs");
    expect(without(body)).toEqual(sent.create);
    expect(body.request_id).toMatch(REQUEST_ID);
    expect(config).toEqual({ _expectedUser: "trainer_tp", _expectedBarn: "barn_tp" });
    expect(card(sent.create.name)).toHaveTextContent("Published · Terms version 1");
  });

  test("the screen checks the terms before anything is sent", async () => {
    await open("trainer", responses.list_empty);
    press("New Program");
    fill(sent.create);
    set("Program name", "  ");
    press("Create Program");
    expect(await screen.findByText("Name the program.")).toBeInTheDocument();
    set("Program name", sent.create.name);
    set("Sessions a week", "15");
    press("Create Program");
    expect(await screen.findByText("Sessions a week is a whole number from 1 to 14.")).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  test.each([
    ["no answer", new Error("Network Error")],
    ["a 500", answer(500)],
    ["a 408", answer(408)],
    ["a 429", answer(429)],
    // A lapsed sign-in says nothing about an earlier send of the same request, which may have landed.
    ["a 401", answer(401)],
  ])("after %s the fields stay as sent, and Check Again sends the same program, request id included", async (_, lost) => {
    await open("trainer", responses.list_empty);
    api.post.mockRejectedValueOnce(lost).mockResolvedValueOnce({ data: responses.create });
    press("New Program");
    fill(sent.create);
    press("Create Program");
    expect(await screen.findByText(/We couldn't confirm the program was saved\. Check Again sends the same request/)).toBeInTheDocument();
    expect(screen.getByTestId("training-program-fields")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
    press("Check Again");
    await screen.findByText("Program created.");
    expect(api.post).toHaveBeenCalledTimes(2);
    expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
  });

  test("a refusal says the server's words and frees the form; the next try goes with a new request id", async () => {
    await open("trainer", responses.list_empty);
    api.post.mockRejectedValueOnce(answer(responses.bad_terms.status, responses.bad_terms.detail));
    press("New Program");
    fill(sent.create);
    press("Create Program");
    expect(await screen.findByText(responses.bad_terms.detail)).toBeInTheDocument();
    expect(screen.getByTestId("training-program-fields")).toBeEnabled();
    api.post.mockResolvedValueOnce({ data: responses.create });
    press("Create Program");
    await screen.findByText("Program created.");
    expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
  });

  test("management chooses the program's trainer from the barn's trainers and managers", async () => {
    await open("manager", responses.list_empty);
    api.post.mockResolvedValue({ data: responses.manager_create });
    press("New Program");
    const options = within(screen.getByLabelText("Trainer")).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["Choose a trainer", "manager_tp", "trainer_2", "trainer_tp"]);
    const { trainer_user_id: trainer, ...terms } = sent.manager_create;
    fill(terms);
    press("Create Program");
    expect(await screen.findByText("Choose the program's trainer.")).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
    set("Trainer", trainer);
    press("Create Program");
    await screen.findByText("Program created.");
    expect(without(lastBody("post"))).toEqual(sent.manager_create);
    expect(card(terms.name)).toHaveTextContent("Trainer: trainer_2");
  });
});

describe("a program's terms", () => {
  test("Edit Terms sends the new terms with the version read, and the old terms stay readable", async () => {
    await open("trainer", { items: [responses.create] });
    api.put.mockResolvedValue({ data: responses.terms });
    press("Edit Terms", card(sent.create.name));
    const { version, ...terms } = sent.terms;
    fill(terms);
    press("Save Terms");
    await screen.findByText("Terms saved.");
    expect(api.put.mock.calls[0][0]).toBe(`/training-programs/${responses.create.id}/terms`);
    expect(without(lastBody("put"))).toEqual({ ...terms, version });
    const shown = card(terms.name);
    expect(shown).toHaveTextContent("Published · Terms version 2");
    const earlier = within(shown).getByRole("region", { name: "Earlier terms for " + terms.name });
    expect(earlier).toHaveTextContent(`Terms version 1, replaced ${dateLabel(responses.terms.earlier_terms[0].replaced_at)}`);
    expect(earlier).toHaveTextContent(sent.create.exception_policy);
  });

  test("a version that moved on (409) says the server's words and reads the programs again", async () => {
    await open("trainer", { items: [responses.create] });
    api.put.mockRejectedValue(answer(responses.stale.status, responses.stale.detail));
    press("Edit Terms", card(sent.create.name));
    const { version, ...terms } = sent.terms;
    fill(terms);
    const reads = api.get.mock.calls.filter(([url]) => url === "/training-programs").length;
    press("Save Terms");
    expect(await screen.findByText(responses.stale.detail.message)).toBeInTheDocument();
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/training-programs").length).toBe(reads + 1));
  });

  test("management sees every program with its trainer, and an archived one has no actions but keeps its history", async () => {
    await open("manager", responses.list);
    const archived = card(responses.archive.terms.name);
    expect(archived).toHaveTextContent("Archived · Terms version 3");
    expect(archived).toHaveTextContent("Trainer: trainer_tp");
    expect(within(archived).queryByRole("button")).not.toBeInTheDocument();
    expect(within(archived).getByRole("region", { name: /^Earlier terms/ })).toHaveTextContent(/Terms version 2.*Terms version 1/s);
    expect(card(responses.manager_create.terms.name)).toHaveTextContent("Trainer: trainer_2");
  });
});

describe("a delegate's drafts", () => {
  test("an edit to a live program is saved as a draft, which waits for the trainer", async () => {
    await open("delegate", { items: [responses.terms] });
    const live = card(responses.terms.terms.name);
    expect(within(live).queryByRole("button", { name: "Archive Program" })).not.toBeInTheDocument();
    api.put.mockResolvedValue({ data: responses.delegate_terms });
    press("Edit Terms", live);
    const { version, ...terms } = sent.delegate_terms;
    fill(terms);
    press("Save Draft");
    await screen.findByText("Draft saved. The live terms stay until the trainer applies it.");
    expect(without(lastBody("put"))).toEqual({ ...terms, version });
    const draft = within(card(responses.terms.terms.name)).getByRole("region", { name: /^Draft terms for/ });
    expect(draft).toHaveTextContent("Not live yet. Waiting for trainer_tp to apply it.");
    expect(within(draft).queryByRole("button", { name: "Apply Draft" })).not.toBeInTheDocument();
    expect(within(draft).getByRole("button", { name: "Discard Draft" })).toBeInTheDocument();
  });

  test("a new program is a draft for the one trainer who delegated, who publishes it", async () => {
    await open("delegate", responses.delegate_list);
    api.post.mockResolvedValue({ data: responses.delegate_create });
    press("New Program");
    expect(screen.queryByLabelText("Trainer")).not.toBeInTheDocument();    // one delegator: the server names them
    fill(sent.delegate_create);
    press("Save Draft");
    await screen.findByText("Draft saved. It isn't published until the trainer publishes it.");
    expect(without(lastBody("post"))).toEqual(sent.delegate_create);
    const shown = card(sent.delegate_create.name);
    expect(shown).toHaveTextContent("Draft · Terms version 1");
    // Seen, not only in the page's text: a hidden line's words are still in textContent.
    expect(within(shown).getByText("Not published yet. Waiting for trainer_tp to publish it.")).toBeVisible();
    expect(within(shown).queryByRole("button", { name: "Publish Program" })).not.toBeInTheDocument();
  });

  test("the delegate discards their own draft", async () => {
    await open("delegate", { items: [responses.delegate_terms_again] });
    api.post.mockResolvedValue({ data: responses.discard });
    press("Discard Draft");
    await screen.findByText("Draft discarded.");
    expect(api.post.mock.calls[0][0]).toBe(`/training-programs/${responses.discard.id}/draft-terms/decision`);
    expect(without(lastBody("post"))).toEqual(sent.discard);
  });
});

describe("the trainer's decisions", () => {
  test("Apply Draft makes the draft the new terms version", async () => {
    await open("trainer", { items: [responses.delegate_terms] });
    api.post.mockResolvedValue({ data: responses.apply });
    expect(screen.queryByText(/Waiting for/)).not.toBeInTheDocument();
    press("Apply Draft");
    await screen.findByText("Draft applied.");
    expect(without(lastBody("post"))).toEqual(sent.apply);
    expect(card(responses.apply.terms.name)).toHaveTextContent("Published · Terms version 3");
  });

  test("Publish Program publishes a draft", async () => {
    await open("trainer", { items: [responses.delegate_create] });
    api.post.mockResolvedValue({ data: responses.publish });
    press("Publish Program");
    await screen.findByText("Program published.");
    expect(api.post.mock.calls[0][0]).toBe(`/training-programs/${responses.publish.id}/publish`);
    expect(without(lastBody("post"))).toEqual(sent.publish);
  });

  test("Archive Program asks first, says what archiving means, and sends only on Confirm Archive", async () => {
    await open("trainer", { items: [responses.discard] });
    api.post.mockResolvedValue({ data: responses.archive });
    press("Archive Program");
    expect(screen.getByText("Horses already in it keep their terms. A proposal not yet accepted can't be accepted, "
      + "and no horse can be enrolled in it again.")).toBeInTheDocument();
    press("Cancel");
    expect(api.post).not.toHaveBeenCalled();
    press("Archive Program");
    press("Confirm Archive");
    await screen.findByText("Program archived.");
    expect(api.post.mock.calls[0][0]).toBe(`/training-programs/${responses.archive.id}/archive`);
    expect(without(lastBody("post"))).toEqual(sent.archive);
    expect(card(responses.archive.terms.name)).toHaveTextContent("Archived");
  });
});

// Every other write, with an answer that never came: the same body goes again, request id included, and nothing else
// may be started meanwhile.
test.each([
  ["Save Terms", "trainer", () => responses.create, "put", "terms", () => {
    press("Edit Terms"); const { version, ...terms } = sent.terms; fill(terms); press("Save Terms");
  }, /We couldn't confirm the terms were saved/],
  ["Publish Program", "trainer", () => responses.delegate_create, "post", "publish", () => press("Publish Program"),
    /We couldn't confirm the program was published/],
  ["Confirm Archive", "trainer", () => responses.discard, "post", "archive", () => { press("Archive Program"); press("Confirm Archive"); },
    /We couldn't confirm the program was archived/],
  ["Apply Draft", "trainer", () => responses.delegate_terms, "post", "apply", () => press("Apply Draft"),
    /We couldn't confirm the draft was applied/],
  ["Discard Draft", "delegate", () => responses.delegate_terms_again, "post", "discard", () => press("Discard Draft"),
    /We couldn't confirm the draft was discarded/],
])("%s with no answer keeps its request id, and Check Again sends the same request", async (_, who, program, method, done, act, words) => {
  await open(who, { items: [program()] });
  api[method].mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: responses[done] });
  act();
  expect(await screen.findByText(words)).toBeInTheDocument();
  expect(screen.getAllByRole("button").filter((b) => !b.disabled).map((b) => b.textContent)).toEqual(["Check Again"]);
  press("Check Again");
  await waitFor(() => expect(api[method]).toHaveBeenCalledTimes(2));
  expect(api[method].mock.calls[1]).toEqual(api[method].mock.calls[0]);
  expect(without(api[method].mock.calls[0][1])).toEqual(sent[done]);
  await waitFor(() => expect(screen.queryByText(words)).not.toBeInTheDocument());
});

test("when the signed-in person changes under the page it locks, and nothing more is sent", async () => {
  mockUser = PEOPLE.trainer;
  serve({ items: [responses.create] });
  const { rerender } = render(<MemoryRouter><TrainingPrograms /></MemoryRouter>);
  await screen.findByRole("heading", { name: responses.create.terms.name });
  mockUser = { ...PEOPLE.trainer, id: "someone-else" };
  rerender(<MemoryRouter><TrainingPrograms /></MemoryRouter>);
  expect(await screen.findByText("Training programs are locked. Reopen this page after signing in.")).toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ["refused (403)", answer(responses.refused.status, responses.refused.detail), "You do not have access to training programs."],
  ["off (404)", answer(responses.off.status, responses.off.detail), "Training programs are unavailable."],
])("when the program list is %s the page says so and offers nothing", async (_, refusal, words) => {
  await open("trainer", refusal);
  expect(screen.getByText(words)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "New Program" })).not.toBeInTheDocument();
});
