// Read alignment: a horse missing from a guardian's list has to say why, and how to fix it.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "p1" } }) }));
import { api } from "../lib/api";
import WardAgeNotice from "./WardAgeNotice";

const ward = { kind: "student_profile", target_id: "s1", name: "Robin", relation: "guardian", can_add: true };
const answers = (items) => api.get.mockResolvedValue({ data: { items } });

test("nothing shows when nobody is waiting, which is every viewer with the switch off", async () => {
  answers([]);
  render(<WardAgeNotice />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(screen.queryByTestId("ward-age-notice")).toBeNull();
});

test("nothing shows when the list can't be read", async () => {
  api.get.mockRejectedValue({ response: { status: 500 } });
  render(<WardAgeNotice />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(screen.queryByTestId("ward-age-notice")).toBeNull();
});

test("it says why and takes the date, then reloads the page's horses", async () => {
  answers([ward]);
  api.put.mockResolvedValue({ data: {} });
  const onSaved = jest.fn();
  render(<WardAgeNotice onSaved={onSaved} />);
  expect(await screen.findByTestId("ward-age-s1")).toHaveTextContent("We need Robin's date of birth before you can act for them here. Until then, horses they own won't show on this page. Add it below, or ask your barn.");
  answers([]);
  fireEvent.change(screen.getByTestId("missing-age-input-s1"), { target: { value: "2012-03-01" } });
  fireEvent.click(screen.getByTestId("missing-age-save-s1"));
  await waitFor(() => expect(onSaved).toHaveBeenCalled());
  expect(api.put).toHaveBeenCalledWith("/me/ages-to-record/student_profile/s1", { birthdate: "2012-03-01" });
  await waitFor(() => expect(screen.queryByTestId("ward-age-notice")).toBeNull());
});

test("where the date can't be saved it sends them to the barn, with no form", async () => {
  answers([{ ...ward, can_add: false }]);
  render(<WardAgeNotice />);
  expect(await screen.findByTestId("ward-age-s1")).toHaveTextContent("Ask your barn to add it.");
  expect(screen.queryByTestId("missing-age-input-s1")).toBeNull();
});
