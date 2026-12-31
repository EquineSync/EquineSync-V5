// FF-46-R006: one service plan, for either side, against what the routes really return
// (backend/tests/test_service_plan_screen_contract.py writes the fixture). A decision is sent against the exact terms
// the comparison showed (terms_hash) or the pause as shown (effects_hash); every form builds the body the route took
// there; a pending or declined proposal leaves the agreed terms on screen; "Ending soon" offers Renew Unchanged,
// Renew With Changes and End as Agreed; nothing resumes from a pause until a return is recorded.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import routes from "../../pages/__fixtures__/service_plan_routes.json";
import ServicePlanDetail from "./ServicePlanDetail";
import { api } from "../../lib/api";
import { cents, day, pagePath, planRoute, plusDays } from "../../lib/servicePlans";

let mockUser = { id: "owner-1", role: "horse_owner", barn_id: "sp-barn" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));

const R = routes.responses;
const SENT = routes.sent;
const fail = (status, detail) => Promise.reject(Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } }));
const lost = () => Promise.reject(Object.assign(new Error("Network Error"), { request: {} }));   // no answer came back
const ok = (data) => () => Promise.resolve({ data });
let reads;   // url -> () => promise
const served = (plan, compares = {}) => {
  reads = { [planRoute(plan.id)]: ok(plan) };
  Object.entries(compares).forEach(([number, data]) => { reads[`${planRoute(plan.id)}/versions/${number}/compare`] = ok(data); });
};
const show = (side, plan) => render(
  <MemoryRouter initialEntries={[pagePath(side, plan.id)]}>
    <Routes>
      <Route path="/service-provider/service-plans/:planId" element={<ServicePlanDetail side="provider" />} />
      <Route path="/me/service-plans/:planId" element={<ServicePlanDetail side="owner" />} />
    </Routes>
  </MemoryRouter>,
);
const plansRead = (plan) => api.get.mock.calls.filter(([url]) => url === planRoute(plan.id)).length;
const posted = () => api.post.mock.calls.map(([url, body]) => [url, body]);
// Every answer already asked for lands: promise chains finish before a timer runs, and act renders what they set.
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation((url) => (reads[url] ? reads[url]() : fail(404, "Not Found")));
});

describe("an offer", () => {
  const plan = R.offered_provider;

  test("the owner accepts it against the terms the comparison showed, and the page shows the plan as it now stands", async () => {
    served(plan, { 1: R.compare_offer });
    api.post.mockResolvedValue({ data: R.accepted });
    show("owner", plan);
    expect(await screen.findByTestId("service-plan-offer-terms")).toHaveTextContent(cents(SENT.offer.terms.price_cents));
    expect(screen.getByTestId("service-plan-state")).toHaveTextContent("Offered");
    expect(screen.getByTestId("service-plan-state-words")).toHaveTextContent("This plan is offered to you. Nothing starts until you accept it.");
    expect(screen.queryByTestId("service-plan-agreed")).toBeNull();
    const accept = screen.getByTestId("service-plan-accept");
    expect(accept).toHaveTextContent("Accept Plan");
    await waitFor(() => expect(accept).not.toBeDisabled());
    fireEvent.click(accept);
    await screen.findByTestId("service-plan-notice");
    expect(posted()).toEqual([[`${planRoute(plan.id)}/versions/1/decision`, SENT.accept]]);
    expect(SENT.accept.terms_hash).toBe(R.compare_offer.terms_hash);
    expect(screen.getByTestId("service-plan-notice")).toHaveTextContent(`Accepted. These terms take effect on ${day(plan.versions[0].effective_from)}.`);
    expect(screen.getByTestId("service-plan-state")).toHaveTextContent("Ending Soon");
    expect(screen.getByTestId("service-plan-agreed-terms")).toHaveTextContent(SENT.offer.terms.service);
    expect(screen.queryByTestId("service-plan-proposal")).toBeNull();
  });

  test("Accept waits for the comparison, and stays held when the comparison is of other terms", async () => {
    let answer;
    reads = { [planRoute(plan.id)]: ok(plan), [`${planRoute(plan.id)}/versions/1/compare`]: () => new Promise((resolve) => { answer = resolve; }) };
    show("owner", plan);
    const accept = await screen.findByTestId("service-plan-accept");
    expect(accept).toBeDisabled();
    expect(screen.getByText("Loading what changes…")).toBeTruthy();
    await act(async () => answer({ data: { ...R.compare_offer, terms_hash: `${R.compare_offer.terms_hash}-other` } }));
    expect(accept).toBeDisabled();
    fireEvent.click(accept);
    expect(api.post).not.toHaveBeenCalled();
  });

  test("the provider sees its own offer waiting, can withdraw it, and is never offered Accept", async () => {
    served(plan, { 1: R.compare_offer });
    api.post.mockResolvedValue({ data: R.offer_declined });
    show("provider", plan);
    expect(await screen.findByTestId("service-plan-state-words")).toHaveTextContent("Offered. The owner hasn't decided yet.");
    expect(screen.queryByTestId("service-plan-accept")).toBeNull();
    expect(screen.queryByTestId("service-plan-decline")).toBeNull();
    fireEvent.click(screen.getByTestId("service-plan-withdraw"));
    // Nothing was ever agreed, so the words say the plan won't start, not that agreed terms stay.
    expect(await screen.findByTestId("service-plan-notice")).toHaveTextContent("Withdrawn. This plan won't start.");
    expect(posted()).toEqual([[`${planRoute(plan.id)}/versions/1/withdraw`, {}]]);
  });

  test("a declined offer reads as Not Agreed on both sides, with nothing left to do", async () => {
    served(R.offer_declined);
    const first = show("owner", R.offer_declined);
    expect(await screen.findByTestId("service-plan-state")).toHaveTextContent("Not Agreed");
    expect(screen.getByTestId("service-plan-state-words")).toHaveTextContent("Not agreed: you declined the offer.");
    expect(screen.queryByTestId("service-plan-actions")).toBeNull();
    expect(screen.queryByTestId("service-plan-proposal")).toBeNull();
    first.unmount();
    show("provider", R.offer_declined);
    expect(await screen.findByTestId("service-plan-state-words")).toHaveTextContent("Not agreed: the owner declined the offer.");
    expect(within(screen.getByTestId("service-plan-history")).getByTestId("service-plan-history-version-1")).toHaveTextContent("Declined.");
  });
});

describe("a change to an agreed plan", () => {
  test("the owner reads what changes against the agreed version, declines, and the agreed terms stay", async () => {
    const plan = R.renewal_owner;
    served(plan, { 2: R.compare_renewal });
    api.post.mockResolvedValue({ data: R.renewal_declined });
    show("owner", plan);
    const compare = await screen.findByTestId("service-plan-compare");
    expect(compare).toHaveTextContent("Compared with agreed version 1.");
    expect(screen.getByTestId("service-plan-change-price_cents")).toHaveTextContent(`${cents(SENT.offer.terms.price_cents)} → ${cents(SENT.renewal.terms.price_cents)}`);
    expect(screen.getByTestId("service-plan-change-ends_on")).toHaveTextContent(day(SENT.renewal.ends_on));
    expect(screen.queryByTestId("service-plan-change-service")).toBeNull();
    expect(screen.getByTestId("service-plan-accept")).toHaveTextContent("Accept Change");
    expect(screen.getByTestId("service-plan-agreed-terms")).toHaveTextContent(cents(SENT.offer.terms.price_cents));
    fireEvent.click(screen.getByTestId("service-plan-decline"));
    expect(await screen.findByTestId("service-plan-notice")).toHaveTextContent("Declined. The agreed terms stay as they are.");
    expect(posted()).toEqual([[`${planRoute(plan.id)}/versions/2/decision`, SENT.decline]]);
    expect(screen.getByTestId("service-plan-agreed-terms")).toHaveTextContent(cents(SENT.offer.terms.price_cents));
    expect(screen.queryByTestId("service-plan-proposal")).toBeNull();
  });

  test("a decision is sent once, however often it is pressed", async () => {
    const plan = R.renewal_owner;
    served(plan, { 2: R.compare_renewal });
    let answer;
    api.post.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
    show("owner", plan);
    const decline = await screen.findByTestId("service-plan-decline");
    // Both presses land before the page is drawn again, so the button is not yet disabled for the second: only the
    // page's one-write-at-a-time gate keeps it from sending a second decision while the first is unanswered.
    act(() => { fireEvent.click(decline); fireEvent.click(decline); });
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(decline).toHaveTextContent("Declining…");
    fireEvent.click(decline);   // a press once the page is drawn finds the button disabled
    expect(api.post).toHaveBeenCalledTimes(1);
    await act(async () => answer({ data: R.renewal_declined }));
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a refusal says the server's words and reads the plan again; an answer that never came back is never sent again", async () => {
    const plan = R.renewal_owner;
    served(plan, { 2: R.compare_renewal });
    api.post.mockImplementationOnce(() => fail(409, "This proposal was already decided."));
    show("owner", plan);
    fireEvent.click(await screen.findByTestId("service-plan-decline"));
    expect(await screen.findByTestId("service-plan-error")).toHaveTextContent("This proposal was already decided.");
    await waitFor(() => expect(plansRead(plan)).toBe(2));
    api.post.mockImplementationOnce(lost);
    fireEvent.click(screen.getByTestId("service-plan-decline"));
    expect(await screen.findByText("We couldn't confirm that this was saved. The plan has been read again: check it before trying again.")).toBeTruthy();
    await waitFor(() => expect(plansRead(plan)).toBe(3));
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  test("the provider withdraws its own proposed change, and the agreed terms stay", async () => {
    const plan = R.renewal_owner;   // the provider's own renewal, waiting for the owner
    // The plan as the withdraw route answers it: version 2 withdrawn by the provider, nothing pending.
    const withdrawn = { ...plan, status: { ...plan.status, pending_version: null },
      versions: plan.versions.map((v) => (v.number === 2 ? { ...v, status: "withdrawn", decided_side: "provider", decided_at: v.proposed_at } : v)) };
    expect(plan.versions[1].terms.price_cents).not.toBe(plan.versions[0].terms.price_cents);   // so the price says which version is agreed
    served(plan, { 2: R.compare_renewal });
    api.post.mockResolvedValue({ data: withdrawn });
    show("provider", plan);
    fireEvent.click(await screen.findByTestId("service-plan-withdraw"));
    expect(await screen.findByTestId("service-plan-notice")).toHaveTextContent("Withdrawn. The agreed terms stay as they are.");
    expect(screen.queryByTestId("service-plan-proposal")).toBeNull();
    expect(screen.getByTestId("service-plan-agreed-terms")).toHaveTextContent(cents(plan.versions[0].terms.price_cents));
    expect(posted()).toEqual([[`${planRoute(plan.id)}/versions/2/withdraw`, {}]]);
  });

  test("a write answered 401 asks to sign in again: it is not read as unclear, and nothing is read again", async () => {
    const plan = R.renewal_owner;
    served(plan, { 2: R.compare_renewal });
    api.post.mockImplementationOnce(() => fail(401, "Not authenticated"));
    show("owner", plan);
    await waitFor(() => expect(screen.getByTestId("service-plan-accept")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("service-plan-accept"));
    expect(await screen.findByTestId("service-plan-read-signed-out")).toBeTruthy();
    expect(screen.queryByTestId("service-plan-state")).toBeNull();
    expect(plansRead(plan)).toBe(1);   // read as unclear, the plan would have been read again
  });

  test("an accept answered by a timeout or a rate limit reads the plan again, and neither is shown as a refusal", async () => {
    // A 408 or a 429 says nothing about whether the accept landed, as on the offer page: the plan is read again.
    const plan = R.renewal_owner;
    served(plan, { 2: R.compare_renewal });
    api.post.mockImplementationOnce(() => fail(408, "Request Timeout")).mockImplementationOnce(() => fail(429, "Too many requests."));
    show("owner", plan);
    const unsure = "We couldn't confirm that this was saved. The plan has been read again: check it before trying again.";
    await waitFor(() => expect(screen.getByTestId("service-plan-accept")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("service-plan-accept"));
    await waitFor(() => expect(plansRead(plan)).toBe(2));
    expect(screen.getByTestId("service-plan-error")).toHaveTextContent(unsure);
    expect(screen.getByTestId("service-plan-error")).not.toHaveTextContent("Request Timeout");
    await waitFor(() => expect(screen.getByTestId("service-plan-accept")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("service-plan-accept"));
    await waitFor(() => expect(plansRead(plan)).toBe(3));
    expect(screen.getByTestId("service-plan-error")).toHaveTextContent(unsure);
    expect(screen.getByTestId("service-plan-error")).not.toHaveTextContent("Too many requests.");
    expect(api.post).toHaveBeenCalledTimes(2);
  });
});

describe("Ending soon", () => {
  test("the provider renews with changes: the form starts the day after the term ends and sends the body the route took", async () => {
    const plan = R.accepted;
    served(plan);
    api.post.mockResolvedValue({ data: R.renewal_owner });
    show("provider", plan);
    const card = await screen.findByTestId("service-plan-ending-soon");
    expect(card).toHaveTextContent(`The term ends on ${day(plan.status.ends_on)}. Renew it, with or without changes, or let it end on that date.`);
    expect(within(card).getByTestId("service-plan-renew-same")).toHaveTextContent("Renew Unchanged");
    expect(within(card).getByTestId("service-plan-end")).toHaveTextContent("End as Agreed");
    fireEvent.click(within(card).getByTestId("service-plan-renew"));
    expect(screen.getByTestId("change-effective_from")).toHaveValue(SENT.renewal.effective_from);
    expect(screen.getByTestId("change-category")).toBeDisabled();
    expect(screen.queryByTestId("service-plan-supersede")).toBeNull();
    fireEvent.change(screen.getByTestId("change-price"), { target: { value: "95" } });
    fireEvent.change(screen.getByTestId("change-ends_on"), { target: { value: SENT.renewal.ends_on } });
    fireEvent.click(screen.getByTestId("service-plan-change-send"));
    expect(await screen.findByTestId("service-plan-notice")).toHaveTextContent("Proposed. Nothing changes until the other side accepts it.");
    expect(posted()).toEqual([[`${planRoute(plan.id)}/versions`, SENT.renewal]]);
  });

  test("Renew Unchanged keeps the agreed terms and offers the same length of term again", async () => {
    const plan = R.accepted;
    const agreed = plan.versions[0];
    served(plan);
    api.post.mockResolvedValue({ data: R.renewal_owner });
    show("owner", plan);
    fireEvent.click(await screen.findByTestId("service-plan-renew-same"));
    ["service", "category", "price", "cadence", "description", "continues"].forEach((key) => expect(screen.getByTestId(`change-${key}`)).toBeDisabled());
    const from = plusDays(plan.status.ends_on, 1);
    fireEvent.click(screen.getByTestId("service-plan-change-send"));
    await screen.findByTestId("service-plan-notice");
    const [[url, body]] = posted();
    expect(url).toBe(`${planRoute(plan.id)}/versions`);
    expect(body).toEqual({ ...SENT.renewal, terms: agreed.terms, effective_from: from,
      ends_on: plusDays(from, Math.round((Date.parse(agreed.ends_on) - Date.parse(agreed.effective_from)) / 86400000)) });
  });

  test("an agreed month-to-month continuation shows as scheduled; End as Agreed asks first, then sends nothing but the choice", async () => {
    const plan = R.continuation_scheduled;
    const terms = plan.versions[0].continuation_terms;
    served(plan);
    api.post.mockResolvedValue({ data: R.ended_on_date });
    show("owner", plan);
    expect(await screen.findByTestId("service-plan-state")).toHaveTextContent("Continues Monthly");
    const card = screen.getByTestId("service-plan-ending-soon");
    expect(card).toHaveTextContent(`then the plan continues month to month at ${cents(terms.price_cents)} a month, ${terms.notice_days} days' notice to end, as agreed.`);
    expect(within(card).queryByTestId("service-plan-renew")).toBeNull();
    fireEvent.click(within(card).getByTestId("service-plan-end"));
    expect(screen.getByTestId("service-plan-end-confirm")).toHaveTextContent(`It ends on ${day(plan.status.ends_on)}, and the month-to-month continuation won't start. Ending on the agreed date is not ending early.`);
    fireEvent.click(screen.getByTestId("service-plan-end-keep"));
    expect(screen.queryByTestId("service-plan-end-confirm")).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("service-plan-end"));
    fireEvent.click(screen.getByTestId("service-plan-end-send"));
    expect(await screen.findByTestId("service-plan-notice")).toHaveTextContent(`This plan now ends on ${day(R.ended_on_date.end_decisions[0].ends_on)}.`);
    expect(posted()).toEqual([[`${planRoute(plan.id)}/end`, {}]]);
    expect(screen.getByTestId("service-plan-state")).toHaveTextContent("Ending Soon");
    expect(screen.getByTestId("service-plan-state-words")).toHaveTextContent("as you chose.");
    expect(screen.queryByTestId("service-plan-end")).toBeNull();
  });
});

describe("a pause", () => {
  test("the owner proposes one: the form sends the body the route took", async () => {
    const plan = R.accepted;
    served(plan);
    api.post.mockResolvedValue({ data: R.pause_provider });
    show("owner", plan);
    fireEvent.click(await screen.findByTestId("service-plan-propose-pause"));
    expect(screen.getByTestId("pause-starts")).toHaveValue(SENT.pause.starts_on);
    expect(screen.getByTestId("pause-back")).toHaveValue(SENT.pause.expected_return_on);
    fireEvent.click(screen.getByTestId("pause-charges-reduced"));
    fireEvent.change(screen.getByTestId("pause-reduced"), { target: { value: "45" } });
    fireEvent.click(screen.getByTestId("pause-visits-made_up_later"));
    fireEvent.change(screen.getByTestId("pause-end-days"), { target: { value: String(SENT.pause.end_date_effect_days) } });
    fireEvent.change(screen.getByTestId("pause-note"), { target: { value: SENT.pause.effects.note } });
    fireEvent.click(screen.getByTestId("service-plan-pause-send"));
    expect(await screen.findByTestId("service-plan-notice")).toHaveTextContent("Pause proposed. Nothing changes until the other side accepts it.");
    expect(posted()).toEqual([[`${planRoute(plan.id)}/pauses`, SENT.pause]]);
  });

  test("a pause that starts before today is refused here and nothing is sent", async () => {
    served(R.accepted);
    show("owner", R.accepted);
    fireEvent.click(await screen.findByTestId("service-plan-propose-pause"));
    fireEvent.change(screen.getByTestId("pause-starts"), { target: { value: plusDays(R.accepted.status.on, -1) } });
    fireEvent.click(screen.getByTestId("service-plan-pause-send"));
    expect(screen.getByTestId("service-plan-error")).toHaveTextContent("A pause starts today or later.");
    expect(api.post).not.toHaveBeenCalled();
  });

  // Q10: a reduced charge is lower than the plan's price on the pause's start date, here as on the server.
  test("a reduced charge as high as the plan's price when the pause starts is refused here and nothing is sent", async () => {
    const plan = R.accepted;
    const price = plan.versions[0].terms.price_cents;
    served(plan);
    show("owner", plan);
    fireEvent.click(await screen.findByTestId("service-plan-propose-pause"));
    expect(screen.getByTestId("pause-starts")).toHaveValue(plan.versions[0].effective_from);
    fireEvent.click(screen.getByTestId("pause-charges-reduced"));
    fireEvent.change(screen.getByTestId("pause-reduced"), { target: { value: (price / 100).toFixed(2) } });
    fireEvent.click(screen.getByTestId("service-plan-pause-send"));
    expect(screen.getByTestId("service-plan-error")).toHaveTextContent(
      `The reduced charge must be lower than ${cents(price)}, the plan's price when the pause starts.`);
    expect(api.post).not.toHaveBeenCalled();
  });

  test("the server's refusal of a reduced charge says its words and keeps the form open", async () => {
    served(R.accepted);
    api.post.mockImplementationOnce(() => fail(422, "A reduced charge must be lower than the plan's price when the pause starts."));
    show("owner", R.accepted);
    fireEvent.click(await screen.findByTestId("service-plan-propose-pause"));
    fireEvent.click(screen.getByTestId("pause-charges-reduced"));
    fireEvent.change(screen.getByTestId("pause-reduced"), { target: { value: "45" } });
    fireEvent.click(screen.getByTestId("service-plan-pause-send"));
    expect(await screen.findByTestId("service-plan-error")).toHaveTextContent("A reduced charge must be lower than the plan's price when the pause starts.");
    expect(screen.queryByTestId("service-plan-pause-form")).not.toBeNull();
  });

  test("an accept refused because the price came down to the reduced charge says so and reads the plan again", async () => {
    const plan = R.pause_provider;
    served(plan, { 2: R.compare_renewal });
    api.post.mockImplementationOnce(() => fail(409, "The plan's price when this pause starts is no longer above its reduced charge. Decline this pause, then propose a new one with a lower reduced charge."));
    show("provider", plan);
    const card = await screen.findByTestId("service-plan-pause-proposal");
    fireEvent.click(within(card).getByTestId("service-plan-pause-accept"));
    expect(await screen.findByTestId("service-plan-error")).toHaveTextContent("The plan's price when this pause starts is no longer above its reduced charge. Decline this pause, then propose a new one with a lower reduced charge.");
    await waitFor(() => expect(plansRead(plan)).toBe(2));
  });

  test("the provider reads what the pause does and accepts it as shown", async () => {
    const plan = R.pause_provider;
    served(plan, { 2: R.compare_renewal });
    api.post.mockResolvedValue({ data: R.paused });
    show("provider", plan);
    const card = await screen.findByTestId("service-plan-pause-proposal");
    expect(card).toHaveTextContent(`A reduced charge: ${cents(SENT.pause.effects.reduced_price_cents)} each time.`);
    expect(card).toHaveTextContent("Missed visits are made up later.");
    expect(card).toHaveTextContent(`Adds ${SENT.pause.end_date_effect_days} days to the end of the term.`);
    expect(card).toHaveTextContent(`Note: ${SENT.pause.effects.note}`);
    expect(card).toHaveTextContent("The owner proposed this pause. It has no effect until it is accepted.");
    expect(screen.getByTestId("service-plan-state")).not.toHaveTextContent("Paused");
    fireEvent.click(within(card).getByTestId("service-plan-pause-accept"));
    expect(await screen.findByTestId("service-plan-notice")).toHaveTextContent("Pause accepted.");
    expect(posted()).toEqual([[`${planRoute(plan.id)}/pauses/${plan.pauses[0].id}/decision`, SENT.pause_accept]]);
    expect(screen.getByTestId("service-plan-state")).toHaveTextContent("Paused");
    const current = screen.getByTestId("service-plan-current-pause");
    expect(current).toHaveTextContent("Nothing resumes on its own");
    expect(within(current).queryByTestId("service-plan-return")).toBeNull();   // it started today: no return yet
  });

  test("after its first day either side records the return, saying what was checked", async () => {
    const plan = { ...R.paused, status: { ...R.paused.status, on: plusDays(R.paused.status.pause.starts_on, 1) } };
    served(plan);
    api.post.mockResolvedValue({ data: R.renewal_declined });
    show("provider", plan);
    fireEvent.click(await screen.findByTestId("service-plan-return"));
    fireEvent.click(screen.getByTestId("service-plan-return-send"));
    expect(screen.getByTestId("service-plan-error")).toHaveTextContent("Say what was checked before services resume.");
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.change(screen.getByTestId("service-plan-return-review"), { target: { value: "  Sound at the walk and trot.  " } });
    fireEvent.click(screen.getByTestId("service-plan-return-send"));
    expect(await screen.findByTestId("service-plan-notice")).toHaveTextContent("Return recorded. The plan has resumed.");
    expect(posted()).toEqual([[`${planRoute(plan.id)}/pauses/${plan.status.pause.id}/return`, { review: "Sound at the walk and trot." }]]);
  });

  test("a return answered by a timeout reads the plan again; once it has resumed, the page says so and its actions are back", async () => {
    // The return may have landed though its answer did not: the plan read again has no pause, so the form closes.
    const today = plusDays(R.paused.status.pause.starts_on, 1);
    const plan = { ...R.paused, status: { ...R.paused.status, on: today } };
    // The plan as the server reads it once the return landed: the pause returned today, nothing paused, the state
    // what lay under the pause, and version 2 still waiting.
    const { underlying_state: underlying, ...rest } = plan.status;
    const resumed = { ...plan, status: { ...rest, state: underlying, pause: null },
      pauses: plan.pauses.map((p) => (p.id === plan.status.pause.id
        ? { ...p, status: "returned", returned_on: today, return_review: { side: "provider", note: "Sound at the walk and trot.", at: `${today}T10:00:00+00:00` } }
        : p)) };
    let readCount = 0;
    reads = { [planRoute(plan.id)]: () => Promise.resolve({ data: readCount++ === 0 ? plan : resumed }) };
    api.post.mockImplementationOnce(() => fail(408, "Request Timeout"));
    show("provider", plan);
    expect(await screen.findByTestId("service-plan-state")).toHaveTextContent("Paused");
    fireEvent.click(await screen.findByTestId("service-plan-return"));
    fireEvent.change(screen.getByTestId("service-plan-return-review"), { target: { value: "Sound at the walk and trot." } });
    fireEvent.click(screen.getByTestId("service-plan-return-send"));
    await waitFor(() => expect(plansRead(plan)).toBe(2));
    await settle();   // the plan read again lands
    expect(screen.queryByTestId("service-plan-current-pause")).toBeNull();
    expect(screen.getByTestId("service-plan-state")).toHaveTextContent("Ending Soon");
    expect(screen.queryByTestId("service-plan-error")).not.toBeNull();
    expect(screen.getByTestId("service-plan-error")).toHaveTextContent("We couldn't confirm that this was saved. The plan has been read again: check it before trying again.");
    expect(screen.queryByTestId("service-plan-actions")).not.toBeNull();
  });

  test("a return refused because the horse was sold reads the plan again; the plan has ended, so the form closes and the refusal shows", async () => {
    const plan = { ...R.paused, status: { ...R.paused.status, on: plusDays(R.paused.status.pause.starts_on, 1) } };
    // The plan as the server reads it after the sale: ended, though the pause it held is still in its status.
    const sold = { ...plan, terminated: { reason: "horse_sold", at: `${plan.status.on}T09:00:00+00:00` },
      status: { ...plan.status, state: "ended", ended_reason: "horse_sold" } };
    let readCount = 0;
    reads = { [planRoute(plan.id)]: () => Promise.resolve({ data: readCount++ === 0 ? plan : sold }) };
    api.post.mockImplementationOnce(() => fail(409, "This plan ended when the horse was sold."));
    show("provider", plan);
    fireEvent.click(await screen.findByTestId("service-plan-return"));
    fireEvent.change(screen.getByTestId("service-plan-return-review"), { target: { value: "Sound at the walk and trot." } });
    fireEvent.click(screen.getByTestId("service-plan-return-send"));
    await waitFor(() => expect(plansRead(plan)).toBe(2));
    await settle();   // the plan read again lands
    expect(screen.getByTestId("service-plan-state")).toHaveTextContent("Ended");
    expect(screen.queryByTestId("service-plan-current-pause")).toBeNull();
    expect(screen.queryByTestId("service-plan-error")).not.toBeNull();
    expect(screen.getByTestId("service-plan-error")).toHaveTextContent("This plan ended when the horse was sold.");
  });

  test("a return answered by a timeout, while the plan read again still holds the pause, keeps the form, its words and the review typed", async () => {
    const plan = { ...R.paused, status: { ...R.paused.status, on: plusDays(R.paused.status.pause.starts_on, 1) } };
    served(plan);   // read again, the pause still stands: the return did not land
    api.post.mockImplementationOnce(() => fail(408, "Request Timeout"));
    show("provider", plan);
    fireEvent.click(await screen.findByTestId("service-plan-return"));
    fireEvent.change(screen.getByTestId("service-plan-return-review"), { target: { value: "Sound at the walk and trot." } });
    fireEvent.click(screen.getByTestId("service-plan-return-send"));
    await waitFor(() => expect(plansRead(plan)).toBe(2));
    await settle();   // the plan read again lands
    const card = screen.getByTestId("service-plan-current-pause");
    expect(within(card).queryByTestId("service-plan-return-review")).not.toBeNull();
    expect(within(card).getByTestId("service-plan-return-review")).toHaveValue("Sound at the walk and trot.");
    expect(within(card).getByTestId("service-plan-error")).toHaveTextContent("We couldn't confirm that this was saved. The plan has been read again: check it before trying again.");
  });

  test("a pause proposal answered by a timeout keeps its form open while the plan is read again", async () => {
    const plan = R.accepted;
    served(plan);
    api.post.mockImplementationOnce(() => fail(408, "Request Timeout"));
    show("owner", plan);
    fireEvent.click(await screen.findByTestId("service-plan-propose-pause"));
    fireEvent.click(screen.getByTestId("pause-charges-reduced"));
    fireEvent.change(screen.getByTestId("pause-reduced"), { target: { value: "45" } });
    fireEvent.click(screen.getByTestId("pause-visits-made_up_later"));
    fireEvent.change(screen.getByTestId("pause-end-days"), { target: { value: String(SENT.pause.end_date_effect_days) } });
    fireEvent.change(screen.getByTestId("pause-note"), { target: { value: SENT.pause.effects.note } });
    fireEvent.click(screen.getByTestId("service-plan-pause-send"));
    await waitFor(() => expect(plansRead(plan)).toBe(2));
    await settle();   // the plan read again lands
    expect(screen.queryByTestId("service-plan-pause-form")).not.toBeNull();
    expect(within(screen.getByTestId("service-plan-pause-form")).getByTestId("service-plan-error")).toHaveTextContent("We couldn't confirm that this was saved. The plan has been read again: check it before trying again.");
    expect(screen.getByTestId("pause-note")).toHaveValue(SENT.pause.effects.note);
  });
});

describe("reads", () => {
  test("a plan a sale ended offers nothing to do", async () => {
    served(R.sold_provider);
    show("provider", R.sold_provider);
    expect(await screen.findByTestId("service-plan-state")).toHaveTextContent("Ended");
    expect(screen.getByTestId("service-plan-state-words")).toHaveTextContent("This plan ended when the horse was sold.");
    expect(screen.queryAllByRole("button")).toEqual([]);
  });

  test.each([
    [404, "service-plan-read-refused"], [403, "service-plan-read-refused"], [401, "service-plan-read-signed-out"], [500, "service-plan-read-failed"],
  ])("a read answered %s says so and shows no plan", async (status, testid) => {
    reads = { [planRoute("p1")]: () => fail(status, "no") };
    show("owner", { id: "p1" });
    expect(await screen.findByTestId(testid)).toBeTruthy();
    expect(screen.queryByTestId("service-plan-state")).toBeNull();
    expect(screen.getByTestId("service-plan-back-list")).toHaveAttribute("href", "/me/service-plans");
  });
});
