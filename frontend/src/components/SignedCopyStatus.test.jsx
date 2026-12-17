import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";

jest.mock("../lib/openProtectedFile", () => ({ openProtectedFile: jest.fn() }));
import { openProtectedFile } from "../lib/openProtectedFile";
import SignedCopyStatus, { CANNOT_OPEN, NOT_AVAILABLE, SIGNED_COPY_LABEL, TEST_SIGNATURE } from "./SignedCopyStatus";

const doc = (extra = {}) => ({ id: "req-1", kind: "document_request", display_name: "Boarding agreement", ...extra });
const buttons = () => screen.queryAllByRole("button");
const click = async name => { await act(async () => { fireEvent.click(screen.getByRole("button", { name })); }); };

beforeEach(() => { jest.clearAllMocks(); openProtectedFile.mockResolvedValue(true); });

test("it says nothing when the list says nothing about a signed copy", () => {
  const { container } = render(<SignedCopyStatus doc={doc()} />);
  expect(container).toBeEmptyDOMElement();
});

test.each([
  ["kept", "Signed copy kept"],
  ["checking", "Checking the signed copy"],
  ["not_checked", "Signed copy could not be checked. Ask EquineSync support."],
])("a %s copy is said in words", (status, words) => {
  render(<SignedCopyStatus doc={doc({ signed_copy_status: status })} />);
  expect(SIGNED_COPY_LABEL[status]).toBe(words);
  expect(screen.getByText(words)).toBeInTheDocument();
  expect(screen.queryByText(TEST_SIGNATURE)).toBeNull();
  expect(buttons()).toHaveLength(0);
});

test("a sandbox signature is called a test signature, and a live one is not", () => {
  const { rerender } = render(<SignedCopyStatus doc={doc({ signed_copy_status: "kept", signed_copy_test: true })} />);
  expect(screen.getByText("Test signature (DocuSign sandbox), not a legal signature")).toBeInTheDocument();
  rerender(<SignedCopyStatus doc={doc({ signed_copy_status: "kept", signed_copy_test: false })} />);
  expect(screen.queryByText(TEST_SIGNATURE)).toBeNull();
});

test("the downloads appear only when the server says this person may open the copy", () => {
  const { rerender } = render(<SignedCopyStatus doc={doc({ signed_copy_status: "kept", signed_copy_can_open: false })} />);
  expect(buttons()).toHaveLength(0);
  rerender(<SignedCopyStatus doc={doc({ signed_copy_status: "kept", signed_copy_can_open: true })} />);
  expect(buttons().map(b => b.textContent)).toEqual([
    "Download the signed agreement (PDF)", "Download the signing certificate (PDF)"]);
});

test("My Documents asks its own route for each part, naming the card's barn", async () => {
  render(<SignedCopyStatus doc={doc({ signed_copy_status: "kept", signed_copy_can_open: true, barn_id: "barn-1" })} />);
  await click("Download the signed agreement (PDF)");
  expect(openProtectedFile).toHaveBeenLastCalledWith("/owner-portal/documents/req-1/signed-copy",
    "signed-agreement-req-1.pdf", { requestConfig: { params: { part: "document", barn_id: "barn-1" } } });
  await click("Download the signing certificate (PDF)");
  expect(openProtectedFile).toHaveBeenLastCalledWith("/owner-portal/documents/req-1/signed-copy",
    "signing-certificate-req-1.pdf", { requestConfig: { params: { part: "certificate", barn_id: "barn-1" } } });
});

test("the staff list asks the staff route, with no barn in the request", async () => {
  render(<SignedCopyStatus side="staff" doc={doc({ signed_copy_status: "kept", signed_copy_can_open: true, barn_id: "barn-1" })} />);
  await click("Download the signing certificate (PDF)");
  expect(openProtectedFile).toHaveBeenLastCalledWith("/document-signatures/requests/req-1/signed-copy",
    "signing-certificate-req-1.pdf", { requestConfig: { params: { part: "certificate" } } });
});

test("a download that fails says so, and the next one that works clears it", async () => {
  openProtectedFile.mockRejectedValueOnce({ response: { status: 503 } });
  render(<SignedCopyStatus doc={doc({ signed_copy_status: "kept", signed_copy_can_open: true })} />);
  await click("Download the signed agreement (PDF)");
  expect(screen.getByRole("alert")).toHaveTextContent(CANNOT_OPEN);
  expect(CANNOT_OPEN).toBe("This signed copy can't be opened right now. Try again in a moment.");
  await click("Download the signed agreement (PDF)");
  expect(screen.queryByRole("alert")).toBeNull();
});

test.each([403, 404])("a refusal (%s) says the copy is no longer available and takes the downloads away", async (status) => {
  openProtectedFile.mockRejectedValueOnce({ response: { status } });
  render(<SignedCopyStatus doc={doc({ signed_copy_status: "kept", signed_copy_can_open: true })} />);
  await click("Download the signing certificate (PDF)");
  expect(screen.getByRole("alert")).toHaveTextContent(NOT_AVAILABLE);
  expect(NOT_AVAILABLE).toBe("This signed copy is no longer available.");
  expect(screen.queryByText(CANNOT_OPEN)).toBeNull();
  expect(buttons()).toHaveLength(0);
  expect(screen.getByText("Signed copy kept")).toBeInTheDocument();
});

test("a fresh read of the list decides again after a refusal", async () => {
  openProtectedFile.mockRejectedValueOnce({ response: { status: 404 } });
  const row = doc({ signed_copy_status: "kept", signed_copy_can_open: true });
  const { rerender } = render(<SignedCopyStatus doc={row} />);
  await click("Download the signed agreement (PDF)");
  rerender(<SignedCopyStatus doc={row} />);                       // the same row again: what the download said stands
  expect(screen.getByRole("alert")).toHaveTextContent(NOT_AVAILABLE);
  expect(buttons()).toHaveLength(0);
  rerender(<SignedCopyStatus doc={doc({ signed_copy_status: "kept", signed_copy_can_open: true })} />);   // read again
  expect(screen.queryByRole("alert")).toBeNull();
  expect(buttons()).toHaveLength(2);
});

test("a failure with no answer from the server asks to try again and keeps the downloads", async () => {
  openProtectedFile.mockRejectedValueOnce(new Error("Network Error"));
  render(<SignedCopyStatus doc={doc({ signed_copy_status: "kept", signed_copy_can_open: true })} />);
  await click("Download the signed agreement (PDF)");
  expect(screen.getByRole("alert")).toHaveTextContent(CANNOT_OPEN);
  expect(buttons()).toHaveLength(2);
});

test("an ended sign-in clears the line and the downloads and says to sign in again", async () => {
  openProtectedFile.mockRejectedValueOnce({ response: { status: 401 } });
  render(<SignedCopyStatus doc={doc({ signed_copy_status: "kept", signed_copy_test: true, signed_copy_can_open: true })} />);
  await click("Download the signed agreement (PDF)");
  expect(screen.getByTestId("signed-copy-req-1-read-signed-out")).toHaveTextContent("Sign in again to see this.");
  expect(screen.getByRole("link", { name: "Sign in again" })).toHaveAttribute("href", "/login");
  expect(screen.queryByText("Signed copy kept")).toBeNull();
  expect(screen.queryByText(TEST_SIGNATURE)).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(buttons()).toHaveLength(0);
});
