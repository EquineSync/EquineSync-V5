// FF-27-R006: the referral card on /account, against the shapes GET /me/referrals,
// GET /me/referral-code and POST /me/referral return (core.provider_referrals).
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import ReferralCard from "./ReferralCard";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
const mockConfig = {};
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig }) }));

const answer = (over = {}) => ({ items: [], can_refer: true, can_claim: false, ...over });
const row = (over = {}) => ({ id: "ref-1", referred_kind: "barn", status: "pending", created_at: "2026-11-01T00:00:00+00:00", credited_at: null, your_credit: null, you_are: "referrer", ...over });
const serve = (body, code = "K6HQJYSC") => api.get.mockImplementation((url) => Promise.resolve({ data: url === "/me/referrals" ? body : { code, owner_user_id: "u1", created_at: "x" } }));
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => { jest.clearAllMocks(); mockCurrent = true; });

test("stays away while the switch is off, on a refusal, or on a blip", async () => {
  for (const failure of [{ response: { status: 404 } }, { response: { status: 403 } }, { response: { status: 500 } }, new Error("Network Error")]) {
    api.get.mockRejectedValueOnce(failure);
    const { container, unmount } = render(<ReferralCard />);
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    await settle();
    expect(container).toBeEmptyDOMElement();
    unmount();
  }
});

test("stays away for someone with nothing to do here, such as a vet", async () => {
  serve(answer({ can_refer: false }));
  const { container } = render(<ReferralCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await settle();
  expect(container).toBeEmptyDOMElement();
});

test("opening the page makes no code: only asking for it does", async () => {
  serve(answer());
  render(<ReferralCard />);
  fireEvent.click(await screen.findByTestId("referral-show-code"));
  expect(api.get).toHaveBeenCalledWith("/me/referral-code", mockConfig);
  expect(await screen.findByTestId("referral-code")).toHaveTextContent("K6HQJYSC");
  expect(api.get.mock.calls.filter(([url]) => url === "/me/referral-code")).toHaveLength(1);
  expect(api.get.mock.calls[0][0]).toBe("/me/referrals");
});

test("copies the code, and says what to do if the browser refuses", async () => {
  serve(answer());
  const writeText = jest.fn().mockResolvedValueOnce().mockRejectedValueOnce(new Error("denied"));
  Object.assign(navigator, { clipboard: { writeText } });
  render(<ReferralCard />);
  fireEvent.click(await screen.findByTestId("referral-show-code"));
  fireEvent.click(await screen.findByTestId("referral-copy"));
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Code copied."));
  expect(writeText).toHaveBeenCalledWith("K6HQJYSC");
  fireEvent.click(screen.getByTestId("referral-copy"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Select the code and copy it."));
});

test("the claim box shows only when the server says this person can claim", async () => {
  serve(answer());
  const { unmount } = render(<ReferralCard />);
  await screen.findByTestId("referral-card");
  expect(screen.queryByTestId("referral-claim")).toBeNull();
  unmount();
  serve(answer({ can_refer: false, can_claim: true }));
  render(<ReferralCard />);
  expect(await screen.findByTestId("referral-claim")).toBeInTheDocument();
  expect(screen.queryByTestId("referral-show-code")).toBeNull();
});

test("a claim sends the trimmed code once, then reloads", async () => {
  serve(answer({ can_claim: true }));
  let finish;
  api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  render(<ReferralCard />);
  await screen.findByTestId("referral-claim");
  fireEvent.change(screen.getByLabelText(/Were you referred/), { target: { value: " k6hqjysc " } });
  fireEvent.click(screen.getByTestId("referral-claim-submit"));
  fireEvent.click(screen.getByTestId("referral-claim-submit"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/me/referral", { code: "k6hqjysc" }, mockConfig);
  finish({ data: row({ you_are: undefined }) });
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(toast.success).toHaveBeenCalled();
});

test("a refused claim shows the server's words; a transport failure never shows its own", async () => {
  serve(answer({ can_claim: true }));
  api.post.mockRejectedValueOnce({ response: { status: 404, data: { detail: "That referral code was not found." } } });
  render(<ReferralCard />);
  await screen.findByTestId("referral-claim");
  fireEvent.change(screen.getByLabelText(/Were you referred/), { target: { value: "NOPE" } });
  fireEvent.click(screen.getByTestId("referral-claim-submit"));
  expect(await screen.findByTestId("referral-notice")).toHaveTextContent("That referral code was not found.");
  expect(screen.getByLabelText(/Were you referred/)).toHaveValue("NOPE");
  api.post.mockRejectedValueOnce(Object.assign(new Error("Request failed with status code 500"), { response: { status: 500, data: {} } }));
  fireEvent.click(screen.getByTestId("referral-claim-submit"));
  await waitFor(() => expect(screen.getByTestId("referral-notice")).toHaveTextContent("could not be used"));
  expect(screen.getByTestId("referral-notice")).not.toHaveTextContent("status code");
});

test("each referral says where it stands for this person, and names no one", async () => {
  serve(answer({ items: [
    row(),
    row({ id: "ref-2", referred_kind: "trainer", status: "credited", your_credit: "granted" }),
    row({ id: "ref-3", referred_kind: "provider", status: "credited", your_credit: "store_offer_owed" }),
    row({ id: "ref-4", status: "pending", your_credit: "held_no_billing_source" }),
    row({ id: "ref-5", status: "void" }),
    row({ id: "ref-6", you_are: "referee" }),
    row({ id: "ref-7", status: "pending", your_credit: "granted", you_are: "referee" }),    // this side paid, the other held
    row({ id: "ref-8", status: "credited", your_credit: "held_no_billing_source" }),        // never retried again
    row({ id: "ref-11", status: "void", your_credit: "held_no_billing_source" }),
    row({ id: "ref-9", status: "credited", your_credit: null }),
    row({ id: "ref-10", status: "pending", your_credit: "off" }),
  ] }));
  render(<ReferralCard />);
  expect(await screen.findByTestId("referral-ref-1")).toHaveTextContent("A barn you referred");
  expect(screen.getByTestId("referral-ref-1")).toHaveTextContent("Waiting for 60 paid days");
  expect(screen.getByTestId("referral-ref-2")).toHaveTextContent("A trainer you referred");
  expect(screen.getByTestId("referral-ref-2")).toHaveTextContent("Earned");
  expect(screen.getByTestId("referral-ref-3")).toHaveTextContent("Not available yet for app store plans");
  expect(screen.getByTestId("referral-ref-4")).toHaveTextContent("Free time on hold");
  expect(screen.getByTestId("referral-ref-5")).toHaveTextContent("Closed");
  expect(screen.getByTestId("referral-ref-6")).toHaveTextContent("Your account");
  expect(screen.getByTestId("referral-ref-7")).toHaveTextContent("Earned");
  expect(screen.getByTestId("referral-ref-8")).toHaveTextContent("Closed");    // "on hold" only while it can still come
  expect(screen.getByTestId("referral-ref-11")).toHaveTextContent("Closed");
  expect(screen.getByTestId("referral-ref-9")).toHaveTextContent("Closed");    // never "earned" when nothing was given
  expect(screen.getByTestId("referral-ref-10")).toHaveTextContent("Being processed");
});

test("promises only what the code can keep", async () => {
  serve(answer());
  render(<ReferralCard />);
  const card = await screen.findByTestId("referral-card");
  expect(card).toHaveTextContent("you'll get a code to redeem on your own EquineSync subscription");
  expect(card).not.toHaveTextContent(/added|applied automatically/i);
  expect(card).toHaveTextContent("veterinarians can't join referrals yet");
  expect(card).toHaveTextContent("isn't available yet for plans billed through an app store");
});

test("a reply for someone who has since changed is dropped", async () => {
  let reply;
  api.get.mockReturnValueOnce(new Promise((resolve) => { reply = resolve; }));
  const { container } = render(<ReferralCard />);
  mockCurrent = false;
  reply({ data: answer() });
  await settle();
  expect(container).toBeEmptyDOMElement();
});
