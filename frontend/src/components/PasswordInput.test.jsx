import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { PasswordInput } from "./PasswordInput";

const setup = (onSubmit) => render(
  <form onSubmit={(e) => { e.preventDefault(); onSubmit?.(); }} data-testid="form">
    <label htmlFor="pw">Password</label>
    <PasswordInput id="pw" data-testid="pw" defaultValue="longenough1" />
  </form>,
);

test("shows what was typed and hides it again, without sending the form", () => {
  const sent = jest.fn();
  setup(sent);
  const box = screen.getByLabelText("Password");
  expect(box).toHaveAttribute("type", "password");
  fireEvent.click(screen.getByRole("button", { name: "Show password" }));
  expect(box).toHaveAttribute("type", "text");
  expect(box).toHaveAttribute("spellcheck", "false");
  expect(box).toHaveValue("longenough1");
  fireEvent.click(screen.getByRole("button", { name: "Hide password" }));
  expect(box).toHaveAttribute("type", "password");
  expect(sent).not.toHaveBeenCalled();
});

test("hides the password when its form is sent", () => {
  setup();
  fireEvent.click(screen.getByTestId("pw-toggle"));
  fireEvent.submit(screen.getByTestId("form"));
  expect(screen.getByTestId("pw")).toHaveAttribute("type", "password");
});
