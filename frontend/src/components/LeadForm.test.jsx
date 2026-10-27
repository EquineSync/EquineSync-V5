// FF-45-R004: the demo request appears only when the server turns it on, posts
// the signed token and an empty honeypot, needs consent, and never claims a
// send that failed.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import LeadForm from "./LeadForm";

const ON = { data: { enabled: true, form_token: "123.abc", roles: ["barn_owner_or_manager", "trainer"] } };
const mount = () => render(<MemoryRouter><LeadForm /></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); });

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
