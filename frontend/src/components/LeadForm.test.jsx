// FF-45-R004: the demo request appears only when the server turns it on, posts
// the signed token and an empty honeypot, needs consent, and never claims a
// send that failed.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import LeadForm, { CONSENT_VERSION, CONSENT_WORDS, leadFormTiming } from "./LeadForm";

const ON = { data: { enabled: true, form_token: "123.abc", roles: ["barn_owner_or_manager", "trainer"] } };
const mount = (path = "/") => render(<MemoryRouter initialEntries={[path]}><LeadForm /></MemoryRouter>);
// A server that records the consent wording and the page lists the wordings it knows.
const RECORDS = { data: { ...ON.data, consent_versions: ["1"] } };

// The form waits until its token is old enough before posting; most tests skip the wait.
beforeEach(() => { jest.clearAllMocks(); leadFormTiming.minTokenAgeMs = 0; });

async function fill() {
  await userEvent.type(await screen.findByLabelText("Your name"), "Dana Rivers");
  await userEvent.type(screen.getByLabelText("Email"), "dana@example.com");
  await userEvent.selectOptions(screen.getByLabelText("I am a"), "trainer");
}

test("nothing renders while the server has the form off", async () => {
  api.get.mockResolvedValue({ data: { enabled: false } });
  const { container } = mount();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/public/lead-form"));
  expect(container.innerHTML).toBe("");
});

test("a request posts the signed token with an empty honeypot and then thanks the visitor", async () => {
  api.get.mockResolvedValue(ON);
  api.post.mockResolvedValue({ data: { received: true } });
  mount();
  await fill();
  await userEvent.click(screen.getByTestId("lead-form-consent"));
  await userEvent.click(screen.getByTestId("lead-form-submit"));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/public/leads");
  expect(body).toMatchObject({ name: "Dana Rivers", email: "dana@example.com", role: "trainer", consent: true,
    form_token: "123.abc", company_website: null, horse_count: null });
  expect(await screen.findByTestId("lead-form-sent")).toHaveTextContent("Thank you");
});

test("consent is required before anything is sent", async () => {
  api.get.mockResolvedValue(ON);
  mount();
  await fill();
  await userEvent.click(screen.getByTestId("lead-form-submit"));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("lead-form-error")).toHaveTextContent("Please agree to be contacted");
});

test("a failed send says so and keeps the form", async () => {
  api.get.mockResolvedValue(ON);
  api.post.mockRejectedValue({ response: { status: 429 } });
  mount();
  await fill();
  await userEvent.click(screen.getByTestId("lead-form-consent"));
  await userEvent.click(screen.getByTestId("lead-form-submit"));
  expect(await screen.findByTestId("lead-form-error")).toHaveTextContent("Too many requests");
  expect(screen.queryByTestId("lead-form-sent")).toBeNull();
});

test("a timed-out form fetches a fresh token and says nothing was sent", async () => {
  api.get.mockResolvedValueOnce(ON).mockResolvedValue({ data: { ...ON.data, form_token: "999.fresh" } });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "form_expired" } } } });
  mount();
  await fill();
  await userEvent.click(screen.getByTestId("lead-form-consent"));
  await userEvent.click(screen.getByTestId("lead-form-submit"));
  expect(await screen.findByTestId("lead-form-error")).toHaveTextContent("This form timed out");
  expect(screen.queryByTestId("lead-form-sent")).toBeNull();
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  api.post.mockResolvedValue({ data: { received: true } });
  await userEvent.click(screen.getByTestId("lead-form-submit"));
  await waitFor(() => expect(api.post.mock.calls[1][1].form_token).toBe("999.fresh"));
});

test("the honeypot is hidden from assistive technology and the keyboard", async () => {
  api.get.mockResolvedValue(ON);
  mount();
  const trap = await screen.findByText("Company website", { exact: false });
  expect(trap.closest("[aria-hidden='true']")).not.toBeNull();
  expect(trap.querySelector("input")).toHaveAttribute("tabindex", "-1");
});

test("a send right after the token arrives waits until the token is old enough", async () => {
  leadFormTiming.minTokenAgeMs = 600;
  api.get.mockResolvedValue(ON);
  api.post.mockResolvedValue({ data: { received: true } });
  mount();
  await screen.findByLabelText("Your name");
  const loaded = Date.now();
  await fill();
  await userEvent.click(screen.getByTestId("lead-form-consent"));
  await userEvent.click(screen.getByTestId("lead-form-submit"));
  await screen.findByTestId("lead-form-sent");
  expect(Date.now() - loaded).toBeGreaterThanOrEqual(550);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("if the fresh token cannot be fetched the visitor is asked to reload", async () => {
  api.get.mockResolvedValueOnce(ON).mockRejectedValue(new Error("offline"));
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "form_expired" } } } });
  mount();
  await fill();
  await userEvent.click(screen.getByTestId("lead-form-consent"));
  await userEvent.click(screen.getByTestId("lead-form-submit"));
  expect(await screen.findByTestId("lead-form-error")).toHaveTextContent("reload the page");
});

test("the consent words on screen are the words CONSENT_VERSION names", async () => {
  api.get.mockResolvedValue(RECORDS);
  mount();
  expect((await screen.findByTestId("lead-form-consent-words")).textContent).toBe(CONSENT_WORDS);
});

test("a server that lists the wordings is sent the wording's version and the page the form is on", async () => {
  api.get.mockResolvedValue(RECORDS);
  api.post.mockResolvedValue({ data: { received: true } });
  mount("/pricing");
  await fill();
  await userEvent.click(screen.getByTestId("lead-form-consent"));
  await userEvent.click(screen.getByTestId("lead-form-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toMatchObject({ consent: true, consent_version: CONSENT_VERSION, source_page: "/pricing" });
});

test("an older server, which lists no wordings, is sent neither field, so it does not refuse the lead", async () => {
  api.get.mockResolvedValue(ON);
  api.post.mockResolvedValue({ data: { received: true } });
  mount("/pricing");
  await fill();
  await userEvent.click(screen.getByTestId("lead-form-consent"));
  await userEvent.click(screen.getByTestId("lead-form-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const body = api.post.mock.calls[0][1];
  expect(body).not.toHaveProperty("consent_version");
  expect(body).not.toHaveProperty("source_page");
});

test("a wording the server does not know keeps every typed field and asks for a reload", async () => {
  api.get.mockResolvedValue(RECORDS);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "consent_wording_changed" } } } });
  mount();
  await fill();
  await userEvent.type(screen.getByLabelText("Anything we should know (optional)"), "Twenty stalls");
  await userEvent.click(screen.getByTestId("lead-form-consent"));
  await userEvent.click(screen.getByTestId("lead-form-submit"));
  expect(await screen.findByTestId("lead-form-error")).toHaveTextContent(
    "This form has changed since the page opened. Please reload the page and send it again.");
  expect(screen.queryByTestId("lead-form-sent")).toBeNull();
  expect(screen.getByLabelText("Your name")).toHaveValue("Dana Rivers");
  expect(screen.getByLabelText("Email")).toHaveValue("dana@example.com");
  expect(screen.getByLabelText("I am a")).toHaveValue("trainer");
  expect(screen.getByLabelText("Anything we should know (optional)")).toHaveValue("Twenty stalls");
  expect(screen.getByTestId("lead-form-consent")).toBeChecked();
});
