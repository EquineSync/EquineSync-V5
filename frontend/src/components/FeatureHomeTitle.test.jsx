import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import FeatureHomeTitle from "./FeatureHomeTitle";
import { featureHomeForPath } from "../lib/featureHomes";

function Location() { const location = useLocation(); return <output data-testid="path">{location.pathname}{location.search}{location.hash}</output>; }
test("a horse detail title opens the horse directory and drops detail filters", () => {
  render(<MemoryRouter initialEntries={["/horses/horse-1?tab=care#daily"]}><h1><FeatureHomeTitle>Valencia</FeatureHomeTitle></h1><Location /></MemoryRouter>);
  fireEvent.click(screen.getByRole("link", { name: "Valencia" }));
  expect(screen.getByTestId("path")).toHaveTextContent("/horses");
  expect(screen.getByTestId("path").textContent).toBe("/horses");
});
test("billing, AI and owner homes stay in their own feature", () => {
  expect(featureHomeForPath("/billing")).toBe("/billing");
  expect(featureHomeForPath("/billing/trainer-agreements")).toBe("/billing/trainer-agreements");
  expect(featureHomeForPath("/my-bills")).toBe("/my-bills");
  expect(featureHomeForPath("/billing/invoices/invoice-1")).toBe("/my-bills");
  expect(featureHomeForPath("/billing/provider-invoices/provider-1/")).toBe("/my-bills");
  expect(featureHomeForPath("/ai-automation")).toBe("/ai-automation");
  expect(featureHomeForPath("/owner-portal")).toBe("/owner-portal");
  expect(featureHomeForPath("/owner/horses/horse-1")).toBe("/owner-portal");
  expect(featureHomeForPath("/settings/import")).toBe("/settings");
  expect(featureHomeForPath("/unknown/internal/route")).toBeNull();
});
test("unregistered and non-router titles are ordinary headings", () => {
  const { unmount } = render(<h1><FeatureHomeTitle>Public title</FeatureHomeTitle></h1>);
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  unmount();
  render(<MemoryRouter initialEntries={["/login"]}><h1><FeatureHomeTitle>Sign in</FeatureHomeTitle></h1></MemoryRouter>);
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
});
