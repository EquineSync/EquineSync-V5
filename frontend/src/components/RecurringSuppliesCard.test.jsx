// Founder B7 phase 4: staff recommend a recurring supply; the owner answers it and keeps Recurring orders.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { RecurringOrdersCard, StaffSuppliesCard } from "./RecurringSuppliesCard";

beforeEach(() => jest.resetAllMocks());
const OWNERS = { horse: { id: "h1", name: "Comet" }, owners_not_shown: 1, owners: [{ user_id: "o1", name: "Dana" }] };
const REC = { id: "crec_1", item_name: "Joint supplement", kind: "supplement", how_often: "One scoop daily", horse_name: "Comet",
  from_name: "Avery", status: "open", purchase_url: "https://www.feedstore.example.com/joint", purchase_site: "feedstore.example.com" };
const ORDER = { id: "ro_1", item_name: "Senior feed", kind: "feed", how_often: "Two bags a month", horse_name: "Comet", version: 3 };

test("the staff card is hidden from someone who may not recommend for the horse", async () => {
  api.get.mockImplementation((url) => url.endsWith("/capabilities") ? Promise.resolve({ data: { enabled: true, may_advise: true } })
    : Promise.reject({ response: { status: 403 } }));
  const { container } = render(<StaffSuppliesCard horseId="h1" />);
  await act(async () => {});
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("staff send a recurring-supply recommendation with how often and a link", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true, may_advise: true } : OWNERS }));
  api.post.mockResolvedValue({ data: { notice: { outcome: "sent" } } });
  render(<StaffSuppliesCard horseId="h1" />);
  expect(await screen.findByTestId("staff-supplies")).toHaveTextContent("1 owner(s) can't be reached here");
  fireEvent.change(screen.getByLabelText("Kind of supply"), { target: { value: "medication" } });
  fireEvent.change(screen.getByLabelText("Recommended supply"), { target: { value: "Ulcer paste" } });
  expect(screen.getByTestId("staff-supplies-send")).toBeDisabled();  // how often is required
  fireEvent.change(screen.getByLabelText("How often"), { target: { value: "One tube daily for 28 days" } });
  expect(screen.getByTestId("staff-supplies-send")).toBeDisabled();  // the care instructions travel with it (B7-4)
  fireEvent.change(screen.getByLabelText("Care instructions"), { target: { value: "One tube before breakfast." } });
  fireEvent.change(screen.getByLabelText("Purchase link"), { target: { value: "https://shop.example.com/paste" } });
  fireEvent.click(screen.getByTestId("staff-supplies-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/consumable-recommendations", expect.objectContaining({
    horse_id: "h1", owner_user_id: "o1", item_name: "Ulcer paste", kind: "medication", how_often: "One tube daily for 28 days",
    instructions: "One tube before breakfast.",
    purchase_url: "https://shop.example.com/paste", request_id: expect.stringMatching(/^crec-/) })));
});

test("the owner answers a recommendation and keeps their recurring orders", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true }
    : url === "/recurring-orders" ? [ORDER] : [REC] }));
  api.post.mockResolvedValue({ data: {} });
  const { toast } = require("sonner");
  render(<RecurringOrdersCard horses={[{ id: "h1", name: "Comet" }]} />);
  const rec = await screen.findByTestId("supply-rec-crec_1");
  expect(rec).toHaveTextContent("Supplement · One scoop daily · for Comet · from Avery");
  expect(screen.getAllByRole("link")[0]).toHaveAttribute("rel", "noopener noreferrer nofollow");
  expect(screen.getByTestId("recurring-order-ro_1")).toHaveTextContent("Specialized feed · Two bags a month · for Comet");
  fireEvent.click(screen.getByText("I bought it"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/consumable-recommendations/crec_1/decision", { status: "bought" }));
  // The answer came back without an order yet (it is added on the next look): the toast says so.
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Marked bought. It will be added to the recurring orders shortly."));
  await waitFor(() => expect(screen.getByText("Remove")).toBeEnabled());
  fireEvent.click(screen.getByText("Remove"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/recurring-orders/ro_1/archive", { version: 3 }));
});

test("the owner adds a recurring order by hand for one of their horses", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true } : [] }));
  api.post.mockResolvedValue({ data: {} });
  render(<RecurringOrdersCard horses={[{ id: "h1", name: "Comet" }]} />);
  expect(await screen.findByText("No recurring orders yet.")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Supply"), { target: { value: "Senior feed" } });
  fireEvent.change(screen.getByLabelText("Kind"), { target: { value: "feed" } });
  fireEvent.change(screen.getByLabelText("How often"), { target: { value: "Two bags a month" } });
  fireEvent.change(screen.getByLabelText("For horse"), { target: { value: "h1" } });
  fireEvent.click(screen.getByTestId("recurring-order-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/recurring-orders", expect.objectContaining({
    item_name: "Senior feed", kind: "feed", how_often: "Two bags a month", horse_id: "h1", request_id: expect.stringMatching(/^order-/) })));
});

test("a failed load says so instead of showing an empty list", async () => {
  api.get.mockImplementation((url) => url.endsWith("/capabilities") ? Promise.resolve({ data: { enabled: true } })
    : Promise.reject(new Error("offline")));
  render(<RecurringOrdersCard />);
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  expect(screen.queryByTestId("recurring-order-add")).toBeNull();
});

// Founder B7-5: a verified guardian manages a minor's Recurring orders; the minor reads them.
test("a guardian manages the minor's recurring orders", async () => {
  api.get.mockImplementation((url, config) => Promise.resolve({ data: url.endsWith("/capabilities")
    ? { enabled: true, managed_minors: [{ user_id: "m1", name: "Riley" }] }
    : url === "/recurring-orders" ? (config?.params?.for_user_id === "m1" ? [{ ...ORDER, id: "ro_m", item_name: "Pony feed" }] : [ORDER])
    : [] }));
  api.post.mockResolvedValue({ data: {} });
  render(<RecurringOrdersCard horses={[{ id: "h1", name: "Comet" }]} />);
  expect(await screen.findByTestId("recurring-order-ro_1")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Whose recurring orders"), { target: { value: "m1" } });
  expect(await screen.findByTestId("recurring-order-ro_m")).toHaveTextContent("Pony feed");
  expect(screen.getByText("Riley's recurring orders")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Remove"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/recurring-orders/ro_m/archive", { version: 3 }, { params: { for_user_id: "m1" } }));
});

test("a minor reads recommendations and orders without answering or changing them", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true, read_only: true }
    : url === "/recurring-orders" ? [ORDER] : [REC] }));
  render(<RecurringOrdersCard />);
  expect(await screen.findByTestId("supply-rec-crec_1")).toBeInTheDocument();
  expect(screen.getByTestId("recurring-order-ro_1")).toBeInTheDocument();
  expect(screen.queryByText("I bought it")).toBeNull();
  expect(screen.queryByText("Remove")).toBeNull();
  expect(screen.queryByTestId("recurring-order-add")).toBeNull();
});

test("switching lists clears the horse and shows only that list's recommendations", async () => {
  const MINE = { ...REC, id: "crec_mine", owner_user_id: "me", item_name: "My supplement" };
  const THEIRS = { ...REC, id: "crec_m", owner_user_id: "m1", item_name: "Pony supplement" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities")
    ? { enabled: true, managed_minors: [{ user_id: "m1", name: "Riley" }] }
    : url === "/recurring-orders" ? [] : [MINE, THEIRS] }));
  api.post.mockResolvedValue({ data: {} });
  render(<RecurringOrdersCard horses={[{ id: "h1", name: "Comet" }]} />);
  expect(await screen.findByTestId("supply-rec-crec_mine")).toBeInTheDocument();
  expect(screen.queryByTestId("supply-rec-crec_m")).toBeNull();
  fireEvent.change(screen.getByLabelText("For horse"), { target: { value: "h1" } });
  fireEvent.change(screen.getByLabelText("Whose recurring orders"), { target: { value: "m1" } });
  expect(await screen.findByTestId("supply-rec-crec_m")).toBeInTheDocument();
  expect(screen.queryByTestId("supply-rec-crec_mine")).toBeNull();
  await screen.findByText("No recurring orders yet.");
  fireEvent.change(screen.getByLabelText("Supply"), { target: { value: "Pony feed" } });
  fireEvent.change(screen.getByLabelText("How often"), { target: { value: "Weekly" } });
  fireEvent.click(screen.getByTestId("recurring-order-add"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/recurring-orders", expect.objectContaining({ horse_id: null }),
    { params: { for_user_id: "m1" } }));
});


// Founder B7-4: instructions travel with the recommendation; delivery makes them take effect (medication: a barn lead).
test("staff confirm a delivery, and a barn lead confirms a medication someone else reported", async () => {
  const BOUGHT = { ...REC, id: "crec_b", status: "bought", delivered_by: null, care: { state: "pending_delivery" } };
  const HELD = { ...REC, id: "crec_h", kind: "medication", item_name: "Ulcer paste", status: "bought",
    delivered_by: { id: "o1" }, lead_confirmed_by: null, care: { state: "pending_delivery", held_reason: "medication_awaits_lead_confirmation" } };
  api.get.mockImplementation((url, config) => Promise.resolve({ data: url.endsWith("/capabilities")
    ? { enabled: true, may_advise: true, may_confirm_medication: true }
    : url.endsWith("/owners") ? OWNERS : config?.params?.horse_id ? [BOUGHT, HELD] : [] }));
  api.post.mockResolvedValue({ data: { care: { state: "active" } } });
  render(<StaffSuppliesCard horseId="h1" />);
  expect(await screen.findByTestId("staff-supply-rec-crec_h")).toHaveTextContent("Awaiting barn confirmation");
  fireEvent.click(screen.getByText("Confirm medication arrived"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/consumable-recommendations/crec_h/delivered"));
  await waitFor(() => expect(screen.getByText("Confirm delivered")).toBeEnabled());
  fireEvent.click(screen.getByText("Confirm delivered"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/consumable-recommendations/crec_b/delivered"));
});

test("a staff member who is not a barn lead is not offered the medication confirmation", async () => {
  const HELD = { ...REC, id: "crec_h", kind: "medication", status: "bought", delivered_by: { id: "o1" }, lead_confirmed_by: null,
    care: { state: "pending_delivery", held_reason: "medication_awaits_lead_confirmation" } };
  api.get.mockImplementation((url, config) => Promise.resolve({ data: url.endsWith("/capabilities")
    ? { enabled: true, may_advise: true, may_confirm_medication: false }
    : url.endsWith("/owners") ? OWNERS : config?.params?.horse_id ? [HELD] : [] }));
  render(<StaffSuppliesCard horseId="h1" />);
  expect(await screen.findByTestId("staff-supply-rec-crec_h")).toHaveTextContent("Awaiting barn confirmation");
  expect(screen.queryByText("Confirm medication arrived")).toBeNull();
});

test("the owner sees the care instructions and says a bought item has arrived", async () => {
  const BOUGHT = { ...REC, id: "crec_b", status: "bought", delivered_by: null, instructions: "One scoop in the evening feed.",
    care: { state: "pending_delivery" } };
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true }
    : url === "/recurring-orders" ? [] : [BOUGHT] }));
  api.post.mockResolvedValue({ data: { care: { state: "active" } } });
  const { toast } = require("sonner");
  render(<RecurringOrdersCard />);
  const row = await screen.findByTestId("supply-rec-crec_b");
  expect(row).toHaveTextContent("Care instructions: One scoop in the evening feed.");
  expect(row).toHaveTextContent("Instructions pending delivery");
  expect(screen.queryByText("I bought it")).toBeNull();
  fireEvent.click(screen.getByText("It has arrived"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/consumable-recommendations/crec_b/delivered"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("In the care plan"));
});

test("an owner still sees a medication they reported, waiting for the barn to confirm it", async () => {
  const HELD = { ...REC, id: "crec_h", kind: "medication", item_name: "Ulcer paste", status: "bought", delivered_by: { id: "o1" },
    care: { state: "pending_delivery", held_reason: "medication_awaits_lead_confirmation" } };
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/capabilities") ? { enabled: true }
    : url === "/recurring-orders" ? [] : [HELD] }));
  render(<RecurringOrdersCard />);
  expect(await screen.findByTestId("supply-rec-crec_h")).toHaveTextContent("Awaiting barn confirmation");
  expect(screen.queryByText("It has arrived")).toBeNull();
});
