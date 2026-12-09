import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import SpecialistReportsPanel from "./SpecialistReportsPanel";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

// FF-41-R005: specialist reports on an incident (core/specialist_incidents.py). The routes exist only where
// CARE_SPECIALIST_INCIDENTS_ENABLED is on; anywhere else this panel shows nothing.
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => `on ${v}`, fmtTime: () => "" }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

const LIST = "/incidents/i1/specialist-reports";
const HORSES = [{ id: "h1", name: "Comet" }, { id: "h2", name: "Bramble" }, { id: "h3", name: "Old Comet", merged: true }];
const report = (over = {}) => ({
  id: "sir_1", incident_id: "i1", kind: "quarantine", version: 4, affected_horse_ids: ["h1", "h2"], affected_locations: ["Barn B"],
  reported_by: { user_id: "g1", name: "Gale Groom" }, created_at: "2026-12-09T06:00:00+00:00", filing_status: "not filed",
  observations: [{ id: "o1", observed_at: "2026-12-09T05:50:00+00:00", observation: "Nasal discharge on Comet", recorded_by: { name: "Gale Groom" } }],
  instructions: [{ id: "n1", kind: "restriction_start", text: "Isolate Comet", issued_by_name: "Dr Vet", issued_by_role: "Veterinarian",
    issued_at: "2026-12-09T06:30:00+00:00", instruction_ref: "V-12", horse_ids: ["h1"], recorded_by: { name: "Morgan Lee" } }],
  planned_moves: [{ id: "p1", horse_id: "h1", from_location: "Barn B", to_location: "Isolation stall", planned_for: "2026-12-09T07:00:00+00:00", recorded_by: { name: "Morgan Lee" } }],
  performed_moves: [], handoff: null, restrictions: { h1: { restricted: true, instruction_id: "n1", since: "2026-12-09T06:30:00+00:00" } },
  clinical_clearance_recorded: false, transport_readiness_recorded: false, ...over });

function serve(list, horses = () => Promise.resolve({ data: HORSES })) {
  api.get.mockImplementation((url) => {
    if (url === LIST) return typeof list === "function" ? list() : list;
    if (url === "/horses") return horses();
    return Promise.reject(new Error(`unexpected read ${url}`));
  });
}
const as = (role, extra = {}) => useAuth.mockReturnValue({ user: { id: `${role}-1`, role, ...extra } });
const show = () => render(<SpecialistReportsPanel incidentId="i1" horseId="h1" />);
// The panel is empty while it reads too, so let every pending answer land before checking that it stays empty.
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockReset();
  api.post.mockReset();
});

describe("where the switch is off nothing new shows", () => {
  test.each([
    ["the routes are not mounted", { response: { status: 404, data: { detail: "Not Found" } } }],
    ["the server refuses the reader", { response: { status: 403, data: { detail: "Specialist incident reports are the barn's" } } }],
  ])("shows nothing when %s", async (_name, refusal) => {
    as("groom");
    serve(Promise.reject(refusal));
    const { container } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(LIST));
    await settle();
    expect(container).toBeEmptyDOMElement();
    expect(api.get).toHaveBeenCalledTimes(1);   // not even the horse list
  });

  test("shows nothing when the answer is not a list", async () => {
    as("groom");
    serve(Promise.resolve({ data: { id: "i1" } }));
    const { container } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(LIST));
    await settle();
    expect(container).toBeEmptyDOMElement();
    expect(api.get).toHaveBeenCalledTimes(1);
  });

  test("asks nothing for a barn owner, who reads incidents but does not hold incident evidence", () => {
    as("barn_owner");
    const { container } = show();
    expect(api.get).not.toHaveBeenCalled();
    expect(container).toBeEmptyDOMElement();
  });

  test.each([
    ["a server error", { response: { status: 502, data: {} } }],
    ["too many requests", { response: { status: 429, data: {} } }],
    ["no connection", new Error("network")],
  ])("shows nothing when the first read fails with %s, since it cannot tell the switch is on", async (_name, failure) => {
    as("groom");
    serve(Promise.reject(failure));
    const { container } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(LIST));
    await settle();
    expect(container).toBeEmptyDOMElement();
    expect(api.get).toHaveBeenCalledTimes(1);
  });

  test("once shown, a failed reload keeps the reports and the open form, and can be asked again", async () => {
    as("groom");
    let reads = 0;
    serve(() => (++reads === 2 ? Promise.reject({ response: { status: 503, data: {} } }) : Promise.resolve({ data: [report({ version: 4 + reads })] })));
    api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "specialist_incident_stale", message: "x" } } } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-open-observation"));
    const form = screen.getByTestId("specialist-observation-form");
    fireEvent.change(within(form).getByLabelText("What you saw, in your own words"), { target: { value: "Coughing" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(await screen.findByTestId("specialist-reports-error")).toHaveTextContent("Specialist reports could not be read again.");
    expect(screen.getByTestId("specialist-report-sir_1")).toBeInTheDocument();
    expect(within(screen.getByTestId("specialist-observation-form")).getByLabelText("What you saw, in your own words")).toHaveValue("Coughing");
    fireEvent.click(within(screen.getByTestId("specialist-reports-error")).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByTestId("specialist-reports-error")).toBeNull());
    expect(reads).toBe(3);
  });
});

describe("reading a report", () => {
  test("each part says what it is: facts, instructions as given, plans apart from moves, and the filing as it stands", async () => {
    as("groom");
    serve(Promise.resolve({ data: [report({ performed_moves: [{ id: "m1", horse_id: "h1", from_location: "Barn B", to_location: "Isolation stall",
      performed_at: "2026-12-09T07:05:00+00:00", performed_by: { name: "Gale Groom" }, planned_move_id: "p1" }],
      handoff: { authority_name: "State vet office", state: "sent", channel: "email", sent_at: "2026-12-09T08:00:00+00:00", evidence_ref: "Sent mail 14" } })] }));
    show();
    const row = await screen.findByTestId("specialist-report-sir_1");
    await within(row).findByText(/Affected: Comet, Bramble, Barn B/);
    expect(row).toHaveTextContent("Quarantine report");
    expect(row).toHaveTextContent("This report is not a filing, a clinical clearance or a transport clearance.");
    expect(within(row).getByTestId("specialist-filing")).toHaveTextContent("Filing: not filed");
    expect(within(row).getByTestId("specialist-restrictions")).toHaveTextContent("Comet: under restriction since on 2026-12-09T06:30:00+00:00");
    expect(within(row).getByTestId("specialist-restrictions")).toHaveTextContent("time passing changes nothing");
    expect(within(row).getByTestId("specialist-observations")).toHaveTextContent("Nasal discharge on Comet (recorded by Gale Groom)");
    expect(within(row).getByTestId("specialist-instructions"))
      .toHaveTextContent("Start a restriction: Isolate Comet. Given by Dr Vet (Veterinarian), on 2026-12-09T06:30:00+00:00, reference V-12, for Comet. Entered by Morgan Lee as given.");
    expect(row).toHaveTextContent("Planned moves (a plan records no move; moves made are listed apart)");
    expect(within(row).getByTestId("specialist-planned")).toHaveTextContent("Comet: Barn B to Isolation stall, planned for");
    expect(within(row).getByTestId("specialist-planned")).toHaveTextContent("A move recorded below carried it out");
    expect(within(row).getByTestId("specialist-moved"))
      .toHaveTextContent("moved by Gale Groom, carrying out the plan for on 2026-12-09T07:00:00+00:00");
    expect(within(row).getByTestId("specialist-handoff")).toHaveTextContent("Handoff to State vet office: Sent, not yet acknowledged. Sent on 2026-12-09T08:00:00+00:00 by email, proof Sent mail 14");
  });

  test("a groom may add an observation or record a move they made; instructions, plans and the handoff are a lead's", async () => {
    as("groom");
    serve(Promise.resolve({ data: [report()] }));
    show();
    const row = await screen.findByTestId("specialist-report-sir_1");
    expect(within(row).getByTestId("specialist-open-observation")).toBeInTheDocument();
    expect(await within(row).findByTestId("specialist-open-move")).toBeInTheDocument();   // once horse names are read
    for (const key of ["instruction", "plan", "handoff"]) expect(within(row).queryByTestId(`specialist-open-${key}`)).toBeNull();
  });

  test("a plan nobody has carried out says so", async () => {
    as("groom");
    serve(Promise.resolve({ data: [report()] }));
    show();
    expect(await screen.findByTestId("specialist-planned")).toHaveTextContent("No move recorded for it yet");
  });

  test("a delegated incident:resolve gives a groom the lead's actions, as on the server", async () => {
    as("groom", { delegated_capabilities: ["incident:resolve"] });
    serve(Promise.resolve({ data: [report()] }));
    show();
    const row = await screen.findByTestId("specialist-report-sir_1");
    await within(row).findByTestId("specialist-open-instruction");
    for (const key of ["plan", "handoff"]) expect(within(row).getByTestId(`specialist-open-${key}`)).toBeInTheDocument();
  });

  test("when horse names cannot be read, no move, plan or instruction is offered and the page says why", async () => {
    as("barn_manager");
    serve(Promise.resolve({ data: [report()] }), () => Promise.reject({ response: { status: 500, data: {} } }));
    show();
    expect(await screen.findByTestId("specialist-horses-error")).toHaveTextContent("Horse names could not be loaded");
    const row = screen.getByTestId("specialist-report-sir_1");
    for (const key of ["move", "plan", "instruction"]) expect(within(row).queryByTestId(`specialist-open-${key}`)).toBeNull();
    expect(within(row).getByTestId("specialist-open-observation")).toBeInTheDocument();
    expect(row).toHaveTextContent("Affected: a horse not in your list, a horse not in your list, Barn B");
  });

  test("a horse the reader cannot name is never offered as a choice", async () => {
    as("barn_manager");
    serve(Promise.resolve({ data: [report({ affected_horse_ids: ["h1", "h9"], restrictions: { h1: { restricted: true, since: "x" }, h9: { restricted: true, since: "x" } } })] }));
    show();
    fireEvent.click(await screen.findByTestId("specialist-open-move"));
    const move = screen.getByTestId("specialist-move-form");
    expect(within(move).getByLabelText("Horse").querySelectorAll("option").length).toBe(1);
    expect(within(move).getByRole("option", { name: "Comet" })).toBeInTheDocument();
    fireEvent.click(within(move).getByRole("button", { name: "Cancel" }));
    fireEvent.click(screen.getByTestId("specialist-open-instruction"));
    const form = screen.getByTestId("specialist-instruction-form");
    fireEvent.change(within(form).getByTestId("specialist-instruction-kind"), { target: { value: "restriction_end" } });
    expect(within(within(form).getByTestId("specialist-instruction-horses")).getAllByRole("checkbox")).toHaveLength(1);
  });

  test("a manager is offered all five; a report naming only places offers no move", async () => {
    as("barn_manager");
    serve(Promise.resolve({ data: [report(), report({ id: "sir_2", affected_horse_ids: [], restrictions: {}, instructions: [], planned_moves: [] })] }));
    show();
    const row = await screen.findByTestId("specialist-report-sir_1");
    await within(row).findByTestId("specialist-open-move");
    for (const key of ["observation", "move", "instruction", "plan", "handoff"]) expect(within(row).getByTestId(`specialist-open-${key}`)).toBeInTheDocument();
    const places = screen.getByTestId("specialist-report-sir_2");
    expect(within(places).queryByTestId("specialist-open-move")).toBeNull();
    expect(within(places).queryByTestId("specialist-open-plan")).toBeNull();
    expect(within(places).getByTestId("specialist-open-instruction")).toBeInTheDocument();
  });
});

describe("recording", () => {
  test("a new report starts from the incident's horse, offers no merged record, and names places one per line", async () => {
    as("working_student");
    serve(Promise.resolve({ data: [] }));
    api.post.mockResolvedValue({ data: { report: report({ id: "sir_9", kind: "fire", observations: [], instructions: [], planned_moves: [], restrictions: {} }), replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-start"));
    const horses = await screen.findByTestId("specialist-new-horses");
    await within(horses).findByText("Bramble");
    expect(within(horses).queryByText("Old Comet")).toBeNull();
    expect(within(horses).getByRole("checkbox", { name: "Comet" })).toBeChecked();
    fireEvent.change(screen.getByTestId("specialist-new-kind"), { target: { value: "fire" } });
    fireEvent.change(screen.getByTestId("specialist-new-observation"), { target: { value: "Smoke from the hay loft" } });
    fireEvent.change(screen.getByTestId("specialist-new-locations"), { target: { value: " Hay loft \n\n Barn B " } });
    fireEvent.click(within(screen.getByTestId("specialist-new-form")).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    const [url, body] = api.post.mock.calls[0];
    expect(url).toBe("/specialist-incidents");
    expect(body).toMatchObject({ incident_id: "i1", kind: "fire", observation: "Smoke from the hay loft", affected_horse_ids: ["h1"],
      affected_locations: ["Hay loft", "Barn B"] });
    expect(body.operation_id).toMatch(/^sir-[A-Za-z0-9-]+$/);
    expect(await screen.findByTestId("specialist-report-sir_9")).toHaveTextContent("Fire report");
  });

  test("a new report whose answer was lost keeps its operation through edits and Cancel, and reads the list again", async () => {
    as("groom");
    serve(Promise.resolve({ data: [] }));
    api.post.mockRejectedValueOnce({ response: { status: 502, data: {} } })
      .mockResolvedValueOnce({ data: { report: report({ id: "sir_9" }), replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-start"));
    await screen.findByTestId("specialist-new-horses");
    fireEvent.change(screen.getByTestId("specialist-new-observation"), { target: { value: "Smoke" } });
    fireEvent.click(within(screen.getByTestId("specialist-new-form")).getByRole("button", { name: "Save" }));
    expect(await within(screen.getByTestId("specialist-new-form")).findByRole("alert"))
      .toHaveTextContent("If the report now shows above, it was saved; otherwise save again.");
    await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === LIST)).toHaveLength(2));
    fireEvent.click(within(screen.getByTestId("specialist-new-form")).getByRole("button", { name: "Cancel" }));
    fireEvent.click(screen.getByTestId("specialist-start"));
    await screen.findByTestId("specialist-new-horses");
    fireEvent.change(screen.getByTestId("specialist-new-observation"), { target: { value: "Smoke from the loft" } });
    fireEvent.click(within(screen.getByTestId("specialist-new-form")).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls[1][1].operation_id).toBe(api.post.mock.calls[0][1].operation_id);
    expect(await screen.findByTestId("specialist-report-sir_9")).toBeInTheDocument();
  });

  test("if the earlier attempt had saved, the report is read back and not saved again", async () => {
    as("groom");
    let reads = 0;
    serve(() => Promise.resolve({ data: ++reads === 1 ? [] : [report({ id: "sir_9" })] }));
    api.post.mockRejectedValueOnce(new Error("network"))
      .mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "specialist_incident_operation_reused",
        message: "This operation was already saved with different details." } } } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-start"));
    await screen.findByTestId("specialist-new-horses");
    fireEvent.change(screen.getByTestId("specialist-new-observation"), { target: { value: "Smoke" } });
    fireEvent.click(within(screen.getByTestId("specialist-new-form")).getByRole("button", { name: "Save" }));
    await within(screen.getByTestId("specialist-new-form")).findByRole("alert");
    fireEvent.change(screen.getByTestId("specialist-new-observation"), { target: { value: "Smoke, more now" } });
    fireEvent.click(within(screen.getByTestId("specialist-new-form")).getByRole("button", { name: "Save" }));
    expect(await screen.findByTestId("specialist-create-note")).toHaveTextContent("Your earlier attempt had already saved this report");
    expect(screen.queryByTestId("specialist-new-form")).toBeNull();
    expect(await screen.findByTestId("specialist-report-sir_9")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  test("a date that cannot be read keeps Save off instead of failing silently", async () => {
    as("groom");
    serve(Promise.resolve({ data: [] }));
    show();
    fireEvent.click(await screen.findByTestId("specialist-start"));
    fireEvent.change(screen.getByTestId("specialist-new-observation"), { target: { value: "Smoke" } });
    fireEvent.change(screen.getByTestId("specialist-new-locations"), { target: { value: "Hay loft" } });
    const save = within(screen.getByTestId("specialist-new-form")).getByRole("button", { name: "Save" });
    expect(save).toBeEnabled();
    fireEvent.change(within(screen.getByTestId("specialist-new-form")).getByLabelText("When you saw it"), { target: { value: "20260-12-09T07:10" } });
    expect(save).toBeDisabled();
  });

  test("too many places, or a place too long, says why Save is off", async () => {
    as("groom");
    serve(Promise.resolve({ data: [] }));
    show();
    fireEvent.click(await screen.findByTestId("specialist-start"));
    fireEvent.change(screen.getByTestId("specialist-new-observation"), { target: { value: "Flood" } });
    fireEvent.change(screen.getByTestId("specialist-new-locations"), { target: { value: "x".repeat(121) } });
    expect(screen.getByTestId("specialist-new-form-hint")).toHaveTextContent("Name at most 50 places, each up to 120 characters.");
  });

  test("a new report needs at least one horse or place", async () => {
    as("groom");
    serve(Promise.resolve({ data: [] }));
    render(<SpecialistReportsPanel incidentId="i1" />);
    fireEvent.click(await screen.findByTestId("specialist-start"));
    fireEvent.change(screen.getByTestId("specialist-new-observation"), { target: { value: "Flooding in the arena" } });
    const save = within(screen.getByTestId("specialist-new-form")).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId("specialist-new-locations"), { target: { value: "Arena" } });
    expect(save).toBeEnabled();
  });

  test("an observation is checked against the version shown and the report then shows the server's answer", async () => {
    as("groom");
    serve(Promise.resolve({ data: [report()] }));
    api.post.mockResolvedValue({ data: { report: report({ version: 5, observations: [...report().observations,
      { id: "o2", observed_at: "2026-12-09T07:10:00+00:00", observation: "Temperature 39.4", recorded_by: { name: "Gale Groom" } }] }), replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-open-observation"));
    const form = screen.getByTestId("specialist-observation-form");
    fireEvent.change(within(form).getByLabelText("When you saw it"), { target: { value: "2026-12-09T07:10" } });
    fireEvent.change(within(form).getByLabelText("What you saw, in your own words"), { target: { value: "Temperature 39.4" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][0]).toBe("/specialist-incidents/sir_1/observations");
    expect(api.post.mock.calls[0][1]).toMatchObject({ expected_version: 4, observation: "Temperature 39.4",
      observed_at: new Date(2026, 11, 9, 7, 10).toISOString() });
    expect(await screen.findByText(/Temperature 39.4/)).toBeInTheDocument();
    expect(screen.queryByTestId("specialist-observation-form")).toBeNull();
  });

  test("after a lost answer the retry is the same entry; a stale refusal makes a new one on the latest version", async () => {
    as("groom");
    let reads = 0;
    serve(() => Promise.resolve({ data: [report({ version: ++reads === 1 ? 4 : 6 })] }));
    api.post
      .mockRejectedValueOnce(new Error("network"))
      .mockRejectedValueOnce({ response: { status: 502, data: {} } })
      .mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "specialist_incident_stale", message: "This report changed. Reload it before saving." } } } })
      .mockResolvedValueOnce({ data: { report: report({ version: 7 }), replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-open-observation"));
    const form = screen.getByTestId("specialist-observation-form");
    fireEvent.change(within(form).getByLabelText("What you saw, in your own words"), { target: { value: "Coughing" } });
    const save = within(form).getByRole("button", { name: "Save" });
    fireEvent.click(save);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    await within(form).findByRole("alert");
    fireEvent.click(save);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    const [first, second] = api.post.mock.calls.map((c) => c[1]);
    expect(second.operation_id).toBe(first.operation_id);   // a 502 may have saved it: still the same entry
    expect(second.expected_version).toBe(4);
    await within(form).findByText("That did not go through. Try again.");
    fireEvent.click(save);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
    expect(api.post.mock.calls[2][1]).toMatchObject({ operation_id: first.operation_id, expected_version: 4 });
    expect(await within(form).findByRole("alert"))
      .toHaveTextContent("This report changed meanwhile. It now shows the latest entries; check them, then save again.");
    await waitFor(() => expect(reads).toBe(2));
    fireEvent.click(within(screen.getByTestId("specialist-observation-form")).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(4));
    const fourth = api.post.mock.calls[3][1];
    expect(fourth.operation_id).not.toBe(first.operation_id);
    expect(fourth.expected_version).toBe(6);
  });

  test("an edit after a lost answer is a new entry", async () => {
    as("groom");
    serve(Promise.resolve({ data: [report()] }));
    api.post.mockRejectedValueOnce(new Error("network")).mockResolvedValueOnce({ data: { report: report({ version: 5 }), replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-open-observation"));
    const form = screen.getByTestId("specialist-observation-form");
    const text = within(form).getByLabelText("What you saw, in your own words");
    fireEvent.change(text, { target: { value: "Coughing" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    await within(form).findByRole("alert");
    fireEvent.change(text, { target: { value: "Coughing, twice" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls[1][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
  });

  test("ending a restriction offers only horses under one, and a restriction names its horses", async () => {
    as("trainer");
    serve(Promise.resolve({ data: [report()] }));
    api.post.mockResolvedValue({ data: { report: report({ version: 5 }), replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-open-instruction"));
    const form = screen.getByTestId("specialist-instruction-form");
    await within(form).findByRole("checkbox", { name: "Bramble" });
    fireEvent.change(within(form).getByTestId("specialist-instruction-kind"), { target: { value: "restriction_end" } });
    const horses = within(form).getByTestId("specialist-instruction-horses");
    expect(within(horses).getAllByRole("checkbox").map((c) => c.parentElement.textContent)).toEqual(["Comet"]);
    fireEvent.change(within(form).getByLabelText("The instruction"), { target: { value: "Isolation can end" } });
    fireEvent.change(within(form).getByLabelText("Given by"), { target: { value: "Dr Vet" } });
    fireEvent.change(within(form).getByLabelText("Their role"), { target: { value: "Veterinarian" } });
    const save = within(form).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    fireEvent.click(within(horses).getByRole("checkbox", { name: "Comet" }));
    fireEvent.click(save);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][0]).toBe("/specialist-incidents/sir_1/instructions");
    expect(api.post.mock.calls[0][1]).toMatchObject({ kind: "restriction_end", text: "Isolation can end", issued_by_name: "Dr Vet",
      issued_by_role: "Veterinarian", instruction_ref: null, horse_ids: ["h1"], expected_version: 4 });
  });

  test("on a report naming only places an instruction starts as a movement; a restriction says it needs a horse", async () => {
    as("trainer");
    serve(Promise.resolve({ data: [report({ affected_horse_ids: [], restrictions: {}, instructions: [], planned_moves: [] })] }));
    show();
    fireEvent.click(await screen.findByTestId("specialist-open-instruction"));
    const form = screen.getByTestId("specialist-instruction-form");
    expect(within(form).getByTestId("specialist-instruction-kind")).toHaveValue("movement");
    fireEvent.change(within(form).getByTestId("specialist-instruction-kind"), { target: { value: "restriction_start" } });
    expect(within(form).getByTestId("specialist-instruction-form-hint")).toHaveTextContent("A restriction needs at least one horse chosen below.");
  });

  test("a handoff marked sent needs how, when and proof, and never offers a step back", async () => {
    as("admin");
    serve(Promise.resolve({ data: [report({ handoff: { authority_name: "State vet office", state: "sent", channel: "email",
      sent_at: "2026-12-09T08:00:00+00:00", evidence_ref: "Sent mail 14" } })] }));
    api.post.mockResolvedValue({ data: { report: report({ version: 5 }), replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-open-handoff"));
    const form = screen.getByTestId("specialist-handoff-form");
    expect(within(within(form).getByTestId("specialist-handoff-state")).getAllByRole("option").map((o) => o.value)).toEqual(["sent", "acknowledged"]);
    const save = within(form).getByRole("button", { name: "Save" });
    expect(save).toBeEnabled();   // sent, with what was recorded
    for (const field of ["How it was sent", "Proof of sending (a reference)"]) {
      const box = within(form).getByLabelText(field);
      const was = box.value;
      fireEvent.change(box, { target: { value: " " } });
      expect(save).toBeDisabled();
      fireEvent.change(box, { target: { value: was } });
    }
    fireEvent.change(within(form).getByTestId("specialist-handoff-state"), { target: { value: "acknowledged" } });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("When the authority acknowledged it"), { target: { value: "2026-12-09T09:00" } });
    fireEvent.change(within(form).getByLabelText("Their acknowledgement (a reference)"), { target: { value: "Case 77" } });
    fireEvent.click(save);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][1]).toMatchObject({ authority_name: "State vet office", state: "acknowledged", channel: "email",
      sent_at: "2026-12-09T08:00:00+00:00", evidence_ref: "Sent mail 14",   // the recorded time, sent back unchanged
      acknowledged_at: new Date(2026, 11, 9, 9, 0).toISOString(), acknowledgement_ref: "Case 77" });
  });

  test("when another lead moved the handoff on, the form starts again from where it now stands", async () => {
    as("admin");
    const sentNow = { authority_name: "State vet office", state: "sent", channel: "email", sent_at: "2026-12-09T08:00:00+00:00", evidence_ref: "Sent mail 14" };
    let reads = 0;
    serve(() => Promise.resolve({ data: [report(++reads === 1 ? { handoff: null } : { version: 6,
      handoff: { ...sentNow, state: "acknowledged", acknowledged_at: "2026-12-09T09:00:00+00:00", acknowledgement_ref: "Case 77" } })] }));
    api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "specialist_incident_stale", message: "x" } } } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-open-handoff"));
    let form = screen.getByTestId("specialist-handoff-form");
    fireEvent.change(within(form).getByLabelText("Authority"), { target: { value: "State vet office" } });
    fireEvent.change(within(form).getByTestId("specialist-handoff-state"), { target: { value: "sent" } });
    fireEvent.change(within(form).getByLabelText("How it was sent"), { target: { value: "email" } });
    fireEvent.change(within(form).getByLabelText("When it was sent"), { target: { value: "2026-12-09T08:00" } });
    fireEvent.change(within(form).getByLabelText("Proof of sending (a reference)"), { target: { value: "Sent mail 14" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(reads).toBe(2));
    form = screen.getByTestId("specialist-handoff-form");
    const select = within(form).getByTestId("specialist-handoff-state");
    await waitFor(() => expect(select).toHaveValue("acknowledged"));
    expect(within(select).getAllByRole("option").map((o) => o.value)).toEqual(["acknowledged"]);
    expect(within(form).getByLabelText("When the authority acknowledged it")).toBeInTheDocument();   // the fields shown match the state shown
    expect(within(form).getByRole("alert")).toHaveTextContent("This report changed meanwhile.");
  });

  test("a draft handoff sends nothing about a send", async () => {
    as("barn_manager");
    serve(Promise.resolve({ data: [report()] }));
    api.post.mockResolvedValue({ data: { report: report({ version: 5 }), replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("specialist-open-handoff"));
    const form = screen.getByTestId("specialist-handoff-form");
    expect(within(form).queryByLabelText("How it was sent")).toBeNull();
    fireEvent.change(within(form).getByLabelText("Authority"), { target: { value: "State vet office" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][1]).toMatchObject({ state: "draft", channel: null, sent_at: null, evidence_ref: null,
      acknowledged_at: null, acknowledgement_ref: null });
  });
});
