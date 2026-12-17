// Three of the four places that offer the withdraw beside their check, on the same terms. CareHandoffPanel has its own test.
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import CareEditorStatus from "./CareEditorStatus";
import FinanceRecovery from "./FinanceRecovery";
import OperationalRecoveryStatus from "./onboarding/OperationalRecoveryStatus";

jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => null }));
const editor = (more = {}) => ({ recovery: { status: "ready" }, pending: true, canWithdraw: true, busy: false, locked: false,
  error: "", check: jest.fn(), withdraw: jest.fn(), ...more });
const button = () => screen.queryByRole("button", { name: "Withdraw this action" });
const PLACES = [["care editors", CareEditorStatus], ["finance editors", FinanceRecovery], ["onboarding and workspace editors", OperationalRecoveryStatus]];

test.each(PLACES)("%s: offered beside the check, and asks the editor once", (_name, Place) => {
  const held = editor();
  render(<Place editor={held} />);
  expect(screen.getByRole("button", { name: /^Check/ })).toBeInTheDocument();
  fireEvent.click(button());
  expect(held.withdraw).toHaveBeenCalledTimes(1);
  expect(held.check).not.toHaveBeenCalled();
});

test.each(PLACES)("%s: not offered before a check has said so, nor with nothing held", (_name, Place) => {
  const { rerender } = render(<Place editor={editor({ canWithdraw: false })} />);
  expect(button()).toBeNull();
  rerender(<Place editor={editor({ pending: false })} />);
  expect(button()).toBeNull();
  rerender(<Place editor={editor({ canWithdraw: undefined })} />);
  expect(button()).toBeNull();
});

test.each(PLACES)("%s: off while the editor is busy or locked", (_name, Place) => {
  const { rerender } = render(<Place editor={editor({ busy: true })} />);
  expect(button()).toBeDisabled();
  rerender(<Place editor={editor({ locked: true })} />);
  expect(button()).toBeDisabled();
});
