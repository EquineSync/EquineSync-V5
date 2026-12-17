// FF-01-R006 (R006-1b), the lead (24 Nov 2026, 00:02Z): a read the server answers 401 means the sign-in has ended. The
// widget says one line, true of every 401, with a link to the sign-in page.
import React from "react";
import { createEvent, fireEvent, render, screen } from "@testing-library/react";
jest.mock("../lib/loginReturn", () => ({ redirectToLoginAfterExpiry: jest.fn() }));
import { redirectToLoginAfterExpiry } from "../lib/loginReturn";
import SignInAgain from "./SignInAgain";

beforeEach(() => { jest.clearAllMocks(); });

test("it says to sign in again, with a link to the sign-in page", () => {
  render(<SignInAgain testid="fragile" />);
  expect(screen.getByTestId("fragile-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(screen.getByRole("link", { name: "Sign in again" })).toHaveAttribute("href", "/login");
});

test("the link loads the sign-in page afresh and keeps the way back, as the app does when a sign-in ends", () => {
  render(<SignInAgain testid="fragile" />);
  const link = screen.getByRole("link", { name: "Sign in again" });
  const click = createEvent.click(link);
  fireEvent(link, click);
  expect(redirectToLoginAfterExpiry).toHaveBeenCalledTimes(1);
  expect(click.defaultPrevented).toBe(true);   // the plain navigation would not keep the way back
});
