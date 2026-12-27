// Founder finding 24 Sep 2026: first and last name as separate fields, City
// instead of an overlapping "City, State" location, country and state chosen
// from lists with the United States first and the states A to Z.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Signup from "./Signup";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ setSession: jest.fn(), user: null }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(() => Promise.resolve({ data: [] })), post: jest.fn() }, tokens: { set: jest.fn() } }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

test("collects first and last name and offers country and state lists", () => {
  render(<MemoryRouter initialEntries={["/signup?role=horse_owner"]}><Signup /></MemoryRouter>);
  expect(screen.getByTestId("signup-first-name")).toBeInTheDocument();
  expect(screen.getByTestId("signup-last-name")).toBeInTheDocument();
  expect(screen.queryByTestId("signup-full-name")).toBeNull();

  const country = screen.getByTestId("signup-country");
  expect(country.tagName).toBe("SELECT");
  expect(country.options[0].value).toBe("United States");
  expect(country.value).toBe("United States");

  const state = screen.getByTestId("signup-state");
  expect(state.tagName).toBe("SELECT");
  const names = Array.from(state.options).map((o) => o.value).filter(Boolean);
  expect(names[0]).toBe("Alabama");
  expect(names[names.length - 1]).toBe("Wyoming");
  expect([...names].sort()).toEqual(names);
  expect(names).toContain("Missouri");

  fireEvent.change(country, { target: { value: "United Kingdom" } });
  expect(screen.getByTestId("signup-state").tagName).toBe("INPUT");
  fireEvent.change(country, { target: { value: "Canada" } });
  expect(Array.from(screen.getByTestId("signup-state").options).map((o) => o.value)).toContain("Ontario");
  expect(screen.getByTestId("signup-location").getAttribute("placeholder")).toBe("Optional");
});


test("the horse owner's profile step offers a breed list with crosses and an age field", async () => {
  render(<MemoryRouter initialEntries={["/signup?role=horse_owner"]}><Signup /></MemoryRouter>);
  fireEvent.change(screen.getByTestId("signup-first-name"), { target: { value: "Ada" } });
  fireEvent.change(screen.getByTestId("signup-last-name"), { target: { value: "Lovelace" } });
  fireEvent.change(screen.getByTestId("signup-email"), { target: { value: "ada@example.test" } });
  fireEvent.change(screen.getByTestId("signup-phone"), { target: { value: "5555550100" } });
  fireEvent.change(screen.getByTestId("signup-state"), { target: { value: "Missouri" } });
  fireEvent.change(screen.getByTestId("signup-password"), { target: { value: "securepass1" } });
  fireEvent.change(screen.getByTestId("signup-password-confirm"), { target: { value: "securepass1" } });
  fireEvent.click(screen.getByTestId("signup-step-next"));
  const breed = await screen.findByTestId("signup-profile-horse_breed");
  expect(breed.tagName).toBe("SELECT");
  const values = Array.from(breed.options).map((o) => o.value);
  expect(values).toContain("Friesian Cross");
  expect(values).toContain("Thoroughbred Cross");
  expect(values).toContain("Grade / unknown");
  const age = screen.getByTestId("signup-profile-horse_age");
  expect(age.getAttribute("type")).toBe("number");
  expect(age.getAttribute("max")).toBe("50");
});
