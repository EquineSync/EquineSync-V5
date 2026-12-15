// The sign-up and password pages' frame. The app shows these pages too, so it must not carry the site's menu or prices.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { AccountShell } from "./AccountShell";

const show = (props) => render(<MemoryRouter><AccountShell testId="page" {...props}><main>Form</main></AccountShell></MemoryRouter>);
const hrefs = () => screen.getAllByRole("link").map((link) => link.getAttribute("href"));

test("it links home from the logo, and to the one page it is given", () => {
  show({ link: { to: "/login", label: "Sign in", testId: "page-link" } });
  expect(screen.getByTestId("page")).toHaveClass("es-light");
  expect(screen.getByTestId("page-link")).toHaveTextContent("Sign in");
  expect([...new Set(hrefs())]).toEqual(["/", "/login"]);
});

test("a page that draws its own logo gets none from the frame", () => {
  show({ logo: false });
  expect(screen.queryByTestId("logo-home-link")).toBeNull();
});
