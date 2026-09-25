// G1 WS-E (ES-FEAT-IDENTITY-004): enrol, confirm with a code, keep the recovery codes; turn off with a code.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import MfaCard from "./MfaCard";

test("enrols and confirms, then shows the recovery codes once", async () => {
  api.get.mockResolvedValueOnce({ data: { enabled: false, recovery_codes_left: 0 } }).mockResolvedValue({ data: { enabled: true, recovery_codes_left: 8 } });
  api.post.mockImplementation((url) => {
    if (url === "/auth/mfa/enroll") return Promise.resolve({ data: { secret: "ABCDEFGH", otpauth_uri: "otpauth://totp/x", qr_svg: "<?xml version='1.0'?><svg xmlns='http://www.w3.org/2000/svg'></svg>" } });
    if (url === "/auth/mfa/confirm") return Promise.resolve({ data: { enabled: true, recovery_codes: ["aaaa-bbbb-cccc", "dddd-eeee-ffff"] } });
    return Promise.resolve({ data: {} });
  });
  render(<MfaCard />);
  fireEvent.click(await screen.findByTestId("mfa-enrol"));
  expect(await screen.findByTestId("mfa-secret")).toHaveTextContent("ABCDEFGH");
  expect(screen.getByTestId("mfa-qr").querySelector("img").getAttribute("src")).toMatch(/^data:image\/svg\+xml;base64,/);
  fireEvent.change(screen.getByTestId("mfa-confirm-code"), { target: { value: "123456" } });
  fireEvent.click(screen.getByTestId("mfa-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/mfa/confirm", { code: "123456" }));
  expect(await screen.findByTestId("mfa-recovery-codes")).toHaveTextContent("aaaa-bbbb-cccc");
  await waitFor(() => expect(screen.getByTestId("mfa-status")).toHaveTextContent("on · 8 recovery codes left"));
});

test("turning off asks for a code", async () => {
  api.get.mockResolvedValue({ data: { enabled: true, recovery_codes_left: 7 } });
  api.post.mockResolvedValue({ data: { enabled: false } });
  render(<MfaCard />);
  fireEvent.click(await screen.findByTestId("mfa-disable"));
  expect(screen.getByTestId("mfa-disable-confirm")).toBeDisabled();
  fireEvent.change(screen.getByTestId("mfa-disable-code"), { target: { value: "aaaa-bbbb-cccc" } });
  fireEvent.click(screen.getByTestId("mfa-disable-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/auth/mfa/disable", { code: "aaaa-bbbb-cccc" }));
});
