// FF-38-R011 O1: the owner's optional horse-week summary marks health-record points.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import HorseWeek from "./HorseWeek";

const context = { source_version: "c".repeat(64), configured: true, omitted: 0, scope: { horse: "June", days: 7 },
  notice: "This summary only restates your horse's records. It is not medical advice for your horse.",
  sources: [{ id: "vet:v1", kind: "vet_record", label: "Vet record" }] };
const receipt = { job: { status: "draft_ready" }, source_current: true,
  summary: { points: [{ text: "The vet's record is titled Lameness check.", health_record: true,
    sources: [{ id: "vet:v1", label: "Vet record" }] }, { text: "June did flatwork.", health_record: false,
    sources: [{ id: "training:t1", label: "Training" }] }], dropped_uncited_points: 0 } };

beforeEach(() => jest.resetAllMocks());

test("renders nothing where the server does not offer it", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const { container } = render(<HorseWeek horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/ai/summaries/horse-week/offered"));
  expect(container).toBeEmptyDOMElement();
});

test("shows the notice and marks only the points drawn from a health record", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/offered") ? { offered: true }
    : url.endsWith("/context") ? context : receipt }));
  api.post.mockResolvedValue({ data: {} });
  render(<HorseWeek horseId="h1" />);
  expect(await screen.findByTestId("summary-horse-week-notice")).toHaveTextContent("not medical advice");
  fireEvent.click(screen.getByTestId("summary-horse-week-prepare"));
  await screen.findByTestId("summary-horse-week-points");
  expect(screen.getByTestId("summary-horse-week-health-0")).toHaveTextContent("not medical advice");
  expect(screen.queryByTestId("summary-horse-week-health-1")).toBeNull();
  expect(api.post.mock.calls[0][1]).toEqual(expect.objectContaining({ subject: "h1" }));
});

test("the caption shows the horse's real name when what is sent says the horse", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/offered") ? { offered: true }
    : { ...context, scope: { horse: "the horse", days: 7 }, shown: { horse: "Lucky Juniper Star" } } }));
  render(<HorseWeek horseId="h1" />);
  expect(await screen.findByText(/A private summary of Lucky Juniper Star's last 7 days/)).toBeInTheDocument();
});

test("a server that sends no separate name still gives the caption one", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/offered") ? { offered: true } : context }));
  render(<HorseWeek horseId="h1" />);
  expect(await screen.findByText(/A private summary of June's last 7 days/)).toBeInTheDocument();
});

test("a horse this owner cannot summarise leaves no dead-end panel", async () => {
  api.get.mockImplementation((url) => (url.endsWith("/offered") ? Promise.resolve({ data: { offered: true } })
    : Promise.reject({ response: { status: 404, data: { detail: { message: "Horse not found." } } } })));
  const { container } = render(<HorseWeek horseId="h-leased" />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/ai/summaries/horse-week/context", { params: { subject: "h-leased" } }));
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});
