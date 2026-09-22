// G1 A15 (V5F-097): the add-on catalog is shown, read-only, and hidden when the read is refused.
import React from "react";
import { render, screen } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
import { api } from "../lib/api";
import AddOnCatalogCard, { addonLabel } from "./AddOnCatalogCard";

test("lists the catalog with what each add-on raises", async () => {
  api.get.mockResolvedValue({ data: { addons: [
    { addon_code: "additional_horse_standard", limit_field: "horse_limit", recurring: true, billing_channel: "web" },
    { addon_code: "some_new_thing", limit_field: null, recurring: false, billing_channel: "web" },
  ] } });
  render(<AddOnCatalogCard />);
  expect(await screen.findByTestId("subscription-addon-additional_horse_standard")).toHaveTextContent("Additional horse");
  expect(screen.getByTestId("subscription-addon-additional_horse_standard")).toHaveTextContent("raises the horse limit · recurring · billed via web");
  expect(screen.getByTestId("subscription-addon-some_new_thing")).toHaveTextContent("Some new thing");
  expect(screen.getByText("2 available")).toBeInTheDocument();
});

test("renders nothing when the catalog read is refused", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const { container } = render(<AddOnCatalogCard />);
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
  expect(addonLabel("extra_storage")).toBe("Extra storage");
});
