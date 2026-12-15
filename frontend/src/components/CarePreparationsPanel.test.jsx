import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import CarePreparationsPanel from "./CarePreparationsPanel";
import { api } from "../lib/api";

// FF-09-R002: preparation records (core/care_preparations.py), in a horse's Feed tab. The list route exists only
// where CARE_PREPARATION_ENABLED is on; anywhere else the panel shows nothing.
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDateTime: (v) => `at ${v}` }));

const LIST = "/horses/h1/care-preparations";
const ROW = { id: "prep_1", horse_id: "h1", outcome: "partial", reason: "Out of alfalfa", prepared_at: "2026-12-09T06:00:00+00:00",
  prepared_by_name: "Gale Groom", items: [{ kind: "hay", item: "Timothy", quantity: 2, unit: "flakes" }],
  checklist: [{ item: "Water bucket clean", result: "fail" }], administration_recorded: false };

const show = (role = "groom") => render(<CarePreparationsPanel horseId="h1" role={role} />);
// The panel is empty while it reads too, so let every pending answer land before checking that it stays empty.
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));
const fill = (i, { kind, item, quantity, unit }) => {
  const row = screen.getByTestId(`care-prep-item-${i}`);
  if (kind) fireEvent.change(within(row).getByLabelText("Kind"), { target: { value: kind } });
  fireEvent.change(within(row).getByLabelText("Item"), { target: { value: item } });
  fireEvent.change(within(row).getByLabelText("Amount"), { target: { value: quantity } });
  fireEvent.change(within(row).getByLabelText("Unit"), { target: { value: unit } });
};

beforeEach(() => {
  jest.clearAllMocks();
});

describe("where the switch is off nothing new shows", () => {
  test.each([
    ["the route is not mounted", { response: { status: 404, data: { detail: "Not Found" } } }],
    ["the reader is not barn staff here", { response: { status: 403, data: { detail: "Barn staff record preparations" } } }],
    ["the server did not answer", { response: { status: 502, data: {} } }],
    ["there is no connection", new Error("network")],
    ["the answer is not a list", null],
  ])("shows nothing when %s", async (_name, failure) => {
    if (failure) api.get.mockRejectedValue(failure);
    else api.get.mockResolvedValue({ data: { detail: "unexpected" } });
    const { container } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(LIST));
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

  test.each(["horse_owner", "veterinarian", "rider", undefined])("asks nothing for a %s", (role) => {
    const { container } = render(<CarePreparationsPanel horseId="h1" role={role} />);   // no default role here
    expect(api.get).not.toHaveBeenCalled();
    expect(container).toBeEmptyDOMElement();
  });
});

describe("staff read and record preparations", () => {
  test("each preparation shows how it went, who and when, what was made ready, its checks and why", async () => {
    api.get.mockResolvedValue({ data: [ROW] });
    show();
    const row = await screen.findByTestId("care-prep-prep_1");
    expect(row).toHaveTextContent("Partly prepared · at 2026-12-09T06:00:00+00:00 · Gale Groom");
    expect(row).toHaveTextContent("Hay: Timothy, 2 flakes");
    expect(row).toHaveTextContent("Check: Water bucket clean, Failed");
    expect(row).toHaveTextContent("Why: Out of alfalfa");
    expect(screen.getByTestId("care-prep-panel")).toHaveTextContent("A preparation is not feeding");
  });

  test("an empty list says so and offers to record one", async () => {
    api.get.mockResolvedValue({ data: [] });
    show("working_student");
    expect(await screen.findByTestId("care-prep-empty")).toHaveTextContent("No preparations recorded yet.");
    expect(screen.getByTestId("care-prep-add")).toBeInTheDocument();
  });

  test("a prepared record sends what was made ready, and the list is read again", async () => {
    api.get.mockResolvedValueOnce({ data: [] }).mockResolvedValueOnce({ data: [ROW] });
    api.post.mockResolvedValue({ data: { preparation: ROW, replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("care-prep-add"));
    expect(screen.queryByTestId("care-prep-reason")).toBeNull();   // a full preparation needs no reason
    const save = screen.getByTestId("care-prep-save");
    expect(save).toBeDisabled();
    fill(0, { kind: "feed", item: "Senior feed", quantity: "1.5", unit: "scoops" });
    fireEvent.click(screen.getByRole("button", { name: "Add a check" }));
    fireEvent.change(within(screen.getByTestId("care-prep-check-0")).getByLabelText("Check"), { target: { value: "Bucket clean" } });
    fireEvent.change(screen.getByTestId("care-prep-when"), { target: { value: "2026-12-09T06:15" } });
    fireEvent.click(save);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    const [url, body] = api.post.mock.calls[0];
    expect(url).toBe("/care-preparations");
    expect(body).toEqual({ operation_id: expect.stringMatching(/^prep-[A-Za-z0-9-]+$/), horse_id: "h1", outcome: "prepared", reason: null,
      items: [{ kind: "feed", item: "Senior feed", quantity: 1.5, unit: "scoops" }],
      checklist: [{ item: "Bucket clean", result: "pass" }], prepared_at: new Date(2026, 11, 9, 6, 15).toISOString() });
    expect(await screen.findByTestId("care-prep-prep_1")).toBeInTheDocument();
    expect(screen.queryByTestId("care-prep-form")).toBeNull();
  });

  test("not prepared asks why and sends no items", async () => {
    api.get.mockResolvedValue({ data: [] });
    api.post.mockResolvedValue({ data: { preparation: ROW, replayed: false } });
    show("trainer");
    fireEvent.click(await screen.findByTestId("care-prep-add"));
    fireEvent.change(screen.getByTestId("care-prep-outcome"), { target: { value: "not_prepared" } });
    expect(screen.queryByTestId("care-prep-item-0")).toBeNull();
    expect(screen.getByTestId("care-prep-save")).toBeDisabled();
    fireEvent.change(screen.getByTestId("care-prep-reason"), { target: { value: "  Horse away at a show  " } });
    fireEvent.click(screen.getByTestId("care-prep-save"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][1]).toMatchObject({ outcome: "not_prepared", reason: "Horse away at a show", items: [] });
  });

  test("a merged profile with nothing left says its preparations moved, not that none were recorded", async () => {
    api.get.mockResolvedValue({ data: [] });
    render(<CarePreparationsPanel horseId="h1" role="groom" merged />);
    expect(await screen.findByTestId("care-prep-merged")).toHaveTextContent("Any preparations it had were moved there");
    expect(screen.queryByTestId("care-prep-empty")).toBeNull();
    expect(screen.queryByTestId("care-prep-add")).toBeNull();
  });

  test("a merged profile shows its preparations but offers no new one", async () => {
    api.get.mockResolvedValue({ data: [ROW] });
    render(<CarePreparationsPanel horseId="h1" role="groom" merged />);
    expect(await screen.findByTestId("care-prep-merged")).toHaveTextContent("record new preparations there");
    expect(screen.queryByTestId("care-prep-add")).toBeNull();
    expect(screen.getByTestId(`care-prep-${ROW.id}`)).toBeInTheDocument();
  });

  test("Cancel waits while a save is on its way, and a failed read afterwards keeps the list with fixed words", async () => {
    let reads = 0;
    api.get.mockImplementation(() => (++reads === 1 ? Promise.resolve({ data: [] })
      : Promise.reject({ response: { status: 404, data: { detail: "Not Found" } } })));
    let land;
    api.post.mockReturnValue(new Promise((resolve) => { land = resolve; }));
    show();
    fireEvent.click(await screen.findByTestId("care-prep-add"));
    fill(0, { item: "Hay", quantity: "3", unit: "flakes" });
    fireEvent.click(screen.getByTestId("care-prep-save"));
    await waitFor(() => expect(screen.getByTestId("care-prep-cancel")).toBeDisabled());
    await act(async () => { land({ data: { preparation: ROW, replayed: false } }); });
    expect(await screen.findByRole("alert")).toHaveTextContent("Preparations could not be read again. Reload the page.");
    expect(screen.queryByText("Not Found")).toBeNull();
    expect(screen.getByTestId("care-prep-panel")).toBeInTheDocument();
  });

  test("a reason typed and then hidden is not sent", async () => {
    api.get.mockResolvedValue({ data: [] });
    api.post.mockResolvedValue({ data: { preparation: ROW, replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("care-prep-add"));
    fireEvent.change(screen.getByTestId("care-prep-outcome"), { target: { value: "partial" } });
    fireEvent.change(screen.getByTestId("care-prep-reason"), { target: { value: "Out of alfalfa" } });
    fireEvent.change(screen.getByTestId("care-prep-outcome"), { target: { value: "prepared" } });
    fill(0, { item: "Hay", quantity: "3", unit: "flakes" });
    fireEvent.click(screen.getByTestId("care-prep-save"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    expect(api.post.mock.calls[0][1]).toMatchObject({ outcome: "prepared", reason: null });
  });

  test("a check added by mistake can be removed, and the form can be left", async () => {
    api.get.mockResolvedValue({ data: [] });
    show();
    fireEvent.click(await screen.findByTestId("care-prep-add"));
    fill(0, { item: "Hay", quantity: "3", unit: "flakes" });
    fireEvent.click(screen.getByRole("button", { name: "Add a check" }));
    expect(screen.getByTestId("care-prep-save")).toBeDisabled();   // an empty check is not saved
    fireEvent.click(screen.getByRole("button", { name: "Remove check 1" }));
    expect(screen.queryByTestId("care-prep-check-0")).toBeNull();
    expect(screen.getByTestId("care-prep-save")).toBeEnabled();
    fireEvent.click(screen.getByTestId("care-prep-cancel"));
    expect(screen.queryByTestId("care-prep-form")).toBeNull();
    expect(screen.getByTestId("care-prep-add")).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("an amount the server would refuse keeps the save off", async () => {
    api.get.mockResolvedValue({ data: [] });
    show();
    fireEvent.click(await screen.findByTestId("care-prep-add"));
    fill(0, { item: "Hay", quantity: "0", unit: "flakes" });
    expect(screen.getByTestId("care-prep-save")).toBeDisabled();
    fill(0, { item: "Hay", quantity: "100001", unit: "flakes" });
    expect(screen.getByTestId("care-prep-save")).toBeDisabled();
    fill(0, { item: "Hay", quantity: "3", unit: "flakes" });
    expect(screen.getByTestId("care-prep-save")).toBeEnabled();
  });

  test("a refusal shows the server's words; a retry of the same details is the same record, changed details a new one", async () => {
    api.get.mockResolvedValue({ data: [] });
    api.post
      .mockRejectedValueOnce({ response: { status: 422, data: { detail: "A preparation cannot be recorded for a future time" } } })
      .mockRejectedValueOnce(new Error("network"))
      .mockResolvedValueOnce({ data: { preparation: ROW, replayed: false } });
    show();
    fireEvent.click(await screen.findByTestId("care-prep-add"));
    fill(0, { item: "Hay", quantity: "3", unit: "flakes" });
    fireEvent.click(screen.getByTestId("care-prep-save"));
    expect(await screen.findByRole("alert")).toHaveTextContent("A preparation cannot be recorded for a future time");
    fireEvent.click(screen.getByTestId("care-prep-save"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(await screen.findByRole("alert")).toHaveTextContent("The preparation could not be saved.");
    expect(api.post.mock.calls[1][1].operation_id).toBe(api.post.mock.calls[0][1].operation_id);
    fireEvent.change(screen.getByTestId("care-prep-when"), { target: { value: "2026-12-09T05:00" } });
    fireEvent.click(screen.getByTestId("care-prep-save"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
    expect(api.post.mock.calls[2][1].operation_id).not.toBe(api.post.mock.calls[0][1].operation_id);
  });
});
