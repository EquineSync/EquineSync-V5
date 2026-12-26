import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import TrainingProgramUpdatePreviews from "./TrainingProgramUpdatePreviews";
import TrainingProgramOwnerUpdates from "./TrainingProgramOwnerUpdates";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "a", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
const day = "2026-10-10";
const horseId = "horse-a";
const empty = { data: { horse_id: horseId, date: day, truncated: false, items: [] } };
const denies = (status, detail = "Private reason") => ({ response: { status, data: { detail } } });
beforeEach(() => api.get.mockReset());
test.each([403,404])("initial %i owner/horse refusal is neutral and offers no entry", async status => {
  api.get.mockRejectedValue(denies(status));
  render(<TrainingProgramOwnerUpdates horseId={horseId} />);
  await waitFor(() => expect(screen.queryByText("These updates are unavailable.")).toBeInTheDocument());
  expect(screen.queryByRole("region", { name: "Training Program Updates" })).toBeNull();
  expect(screen.queryByText("Private reason")).toBeNull();
});
test.each([401,403,404,503])("staff work queue %i distinguishes a refusal, an ended sign-in and a failed read", async status => {
  api.get.mockRejectedValueOnce(denies(status)).mockResolvedValueOnce(empty);
  render(<TrainingProgramUpdatePreviews horseId={horseId} />);
  if (status === 401) expect(await screen.findByRole("link", { name: "Sign in again" })).toHaveAttribute("href", "/login");
  else if (status === 503) {
    expect(await screen.findByText("Owner update previews could not be loaded.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByLabelText("Session date")).toHaveValue(day);
  } else await waitFor(() => expect(screen.queryByText("These previews are unavailable.")).toBeInTheDocument());
  expect(screen.queryByText("Private reason")).toBeNull();
});
test.each(["owner", "staff"])("the server programs-off answer keeps the %s entry silent", async view => {
  api.get.mockRejectedValue(denies(404, "Not found"));
  const { container } = render(view === "owner" ? <TrainingProgramOwnerUpdates horseId={horseId} /> : <TrainingProgramUpdatePreviews horseId={horseId} />);
  await waitFor(() => expect(container).toBeEmptyDOMElement());
  expect(api.get.mock.calls.map(([path]) => path)).toEqual([
    `/horses/${horseId}/${view === "staff" ? "training-update-options" : "training-updates"}`,
  ]);
});
test("a mismatched audience, version or selected text yields no actionable preview", async () => {
  const row = { id: "w", enrollment_id: "enr-a", date: day, slot: 1 };
  api.get.mockResolvedValueOnce({ data: { ...empty.data, items: [row] } })
    .mockResolvedValueOnce({ data: { work_id: row.id, date: day, text: "Unconfirmed", audience: [{ user_id: "x", name: "A" }] } });
  render(<TrainingProgramUpdatePreviews horseId={horseId} />);
  fireEvent.click(await screen.findByRole("button", { name: /preview update/i }));
  await waitFor(() => expect(screen.queryByText("The preview could not be loaded.")).toBeInTheDocument());
  expect(screen.queryByText("Unconfirmed")).toBeNull();
});
test("R009 an owner's update shows its published training goals, and one without them shows no line", async () => {
  const row = (id, extra) => ({ id, horse_id: horseId, date: day, text: `Update ${id}`, delivery: { state: "published" }, ...extra });
  api.get.mockResolvedValue({ data: { horse_id: horseId, items: [row("u1", { goals: ["Lengthen stride", "Balance"] }),
    row("u2", { goals: [] }), row("u3", {})] } });
  render(<TrainingProgramOwnerUpdates horseId={horseId} />);
  expect(await screen.findByText("Training goals: Lengthen stride · Balance")).toBeVisible();
  expect(screen.getAllByText(/Training goals/)).toHaveLength(1);
  expect(screen.getByText("Update u3")).toBeVisible();
});
