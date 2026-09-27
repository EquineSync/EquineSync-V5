// FD-2026-09-27-37: the trainer enters what they receive and sees the
// buyer-facing Package Price as they type; the API gets proceeds in cents.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

import { toast } from "sonner";
import { api } from "../lib/api";
import TrainerPackagesPanel from "./TrainerPackagesPanel";

const legacyPkg = { id: "tpkg_old", name: "Consult", price: 1.07, trainer_proceeds_cents: 100, platform_service_fee_cents: 7, package_price_cents: 107, lesson_credits: 1, active: true };

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url === "/trainer/packages") return Promise.resolve({ data: [legacyPkg] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockReset();
});

test("typing what the trainer receives previews the fee and the buyer price, and submits cents", async () => {
  api.post.mockResolvedValue({ data: {} });
  render(<TrainerPackagesPanel />);
  await userEvent.click(await screen.findByTestId("trainer-package-new"));
  await userEvent.type(screen.getByTestId("trainer-package-name"), "Ten lessons");
  await userEvent.type(screen.getByTestId("trainer-package-proceeds"), "150");
  await userEvent.type(screen.getByTestId("trainer-package-credits"), "10");

  expect(screen.getByTestId("trainer-package-preview-proceeds")).toHaveTextContent("$150.00");
  expect(screen.getByTestId("trainer-package-preview-fee")).toHaveTextContent("$10.50");
  expect(screen.getByTestId("trainer-package-preview-price")).toHaveTextContent("$160.50");

  await userEvent.click(screen.getByTestId("trainer-package-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/trainer/packages", {
    name: "Ten lessons", description: null, trainer_proceeds_cents: 15000, lesson_credits: 10,
  }));
});

test("the fee rounds up to the cent in the preview", async () => {
  render(<TrainerPackagesPanel />);
  await userEvent.click(await screen.findByTestId("trainer-package-new"));
  await userEvent.type(screen.getByTestId("trainer-package-proceeds"), "10.01");
  expect(screen.getByTestId("trainer-package-preview-fee")).toHaveTextContent("$0.71");
  expect(screen.getByTestId("trainer-package-preview-price")).toHaveTextContent("$10.72");
});

test("below the ten dollar floor nothing is sent", async () => {
  render(<TrainerPackagesPanel />);
  await userEvent.click(await screen.findByTestId("trainer-package-new"));
  await userEvent.type(screen.getByTestId("trainer-package-name"), "Tiny");
  await userEvent.type(screen.getByTestId("trainer-package-proceeds"), "9.99");
  await userEvent.type(screen.getByTestId("trainer-package-credits"), "1");
  await userEvent.click(screen.getByTestId("trainer-package-submit"));
  expect(api.post).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("$10.00"));
});

test("the list shows the buyer price and what the trainer receives", async () => {
  render(<TrainerPackagesPanel />);
  expect(await screen.findByTestId("trainer-package-price-tpkg_old")).toHaveTextContent("$1.07");
  expect(screen.getByTestId("trainer-package-proceeds-tpkg_old")).toHaveTextContent("you receive $1.00");
});
