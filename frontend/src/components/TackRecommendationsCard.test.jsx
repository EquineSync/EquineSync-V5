// Founder B7 phase 2: a trainer sees owners' tack and recommends; the owner answers bought or not needed.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { MyTackRecommendations, TrainerTackCard } from "./TackRecommendationsCard";

beforeEach(() => jest.resetAllMocks());
const CLIENT = { horse: { id: "h1", name: "Comet" }, owners_not_shown: 1, owners: [
  { user_id: "o1", name: "Dana", items: [{ id: "otk_1", name: "Jump saddle", category: "saddle", condition: "good" }] }] };
const REC = { id: "trec_1", item_name: "Half pad", horse_name: "Comet", from_name: "Avery", status: "open", note: "For the new saddle",
  purchase_url: "https://www.shop.example.com/pads/42?size=full", purchase_site: "shop.example.com" };

test("the trainer card is hidden from someone who does not advise on the horse", async () => {
  api.get.mockImplementation((url) => url.endsWith("/capabilities") ? Promise.resolve({ data: { enabled: true, may_advise: true } })
    : Promise.reject({ response: { status: 403 } }));
  const { container } = render(<TrainerTackCard horseId="h1" />);
  await act(async () => {});
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("a trainer sees the owners' tack and sends a recommendation with a link", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true, may_advise: true } : CLIENT }));
  api.post.mockResolvedValue({ data: { notice: { outcome: "sent" } } });
  render(<TrainerTackCard horseId="h1" />);
  expect(await screen.findByTestId("trainer-tack-owner-o1")).toHaveTextContent("Jump saddle · saddle · good");
  expect(screen.getByTestId("trainer-tack")).toHaveTextContent("1 owner(s) can't be reached here");
  fireEvent.change(screen.getByLabelText("Recommended item"), { target: { value: "Half pad" } });
  fireEvent.change(screen.getByLabelText("Purchase link"), { target: { value: "https://shop.example.com/pad" } });
  fireEvent.click(screen.getByTestId("trainer-tack-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/tack-recommendations", expect.objectContaining({
    horse_id: "h1", owner_user_id: "o1", item_name: "Half pad", purchase_url: "https://shop.example.com/pad",
    request_id: expect.stringMatching(/^rec-/) })));
});

test("the owner sees a recommendation with its outside link and marks it bought", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true } : [REC] }));
  api.post.mockResolvedValue({ data: {} });
  render(<MyTackRecommendations />);
  const row = await screen.findByTestId("tack-rec-trec_1");
  expect(row).toHaveTextContent("Outside site (shop.example.com):");
  const link = screen.getByRole("link");
  expect(link).toHaveAttribute("href", REC.purchase_url);
  expect(link).toHaveAttribute("rel", "noopener noreferrer nofollow");
  fireEvent.click(screen.getByText("I bought it"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/tack-recommendations/trec_1/decision", { status: "bought" }));
});

test("a minor sees a tack recommendation without answer buttons", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true, read_only: true } : [REC] }));
  render(<MyTackRecommendations />);
  expect(await screen.findByTestId("tack-rec-trec_1")).toBeInTheDocument();
  expect(screen.queryByText("I bought it")).toBeNull();
});
