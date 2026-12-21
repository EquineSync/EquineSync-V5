// #1588: the owner's emergency procedure approvals on the Authorization Record.
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import { ProceduresFields, ProceduresView, approversLine, procedureForm, withProcedures, PROCEDURE_KEYS } from "./EmergencyProcedures";

const SET = { set: true, authorized: true, max_amount: 2500, currency: "USD" };
const ITEMS = {
  approvers: ["owner", "trainers"], surgery_or_referral: "after_reaching_owner",
  referral_hospital: { name: "Valley Equine Hospital", phone: "555-0199" }, transport: "The barn manager.",
  insurance: { insurer: "Mane Mutual", policy_number: "MM-4411", emergency_phone: "555-0123" },
  alternate_contact: { name: "Sam Rivers", phone: "555-0177", relationship: "Sister" },
  euthanasia_if_unreachable: "permitted", drug_reactions: "Penicillin: hives.",
};

test("who may approve names the chosen roles in the clause's order, or says the clause's default applies", () => {
  expect(approversLine({ ...SET, approvers: ["trainers", "owner"] })).toBe("The barn's owner or trainers may approve up to USD 2,500.");
  expect(approversLine({ ...SET, approvers: ["owner", "manager", "trainers"] })).toBe("The barn's owner, manager or trainers may approve up to USD 2,500.");
  expect(approversLine({ ...SET, approvers: ["manager"] })).toBe("The barn's manager may approve up to USD 2,500.");
  expect(approversLine(SET)).toBe("Roles not named: the clause's default applies.");
  expect(approversLine({ ...SET, authorized: false, approvers: ["owner"] })).toBeNull();
  expect(approversLine({ set: false })).toBeNull();
});

test("the read view shows each stored item under its name", () => {
  render(<ProceduresView data={{ ...SET, ...ITEMS }} />);
  expect(screen.getByTestId("emergency-authorization-approvers")).toHaveTextContent("The barn's owner or trainers may approve up to USD 2,500.");
  expect(screen.getByTestId("emergency-authorization-procedure-surgery")).toHaveTextContent("Surgery or Referral:Only After Reaching the Owner");
  expect(screen.getByTestId("emergency-authorization-procedure-hospital")).toHaveTextContent("Valley Equine Hospital · 555-0199");
  expect(screen.getByTestId("emergency-authorization-procedure-transport")).toHaveTextContent("The barn manager.");
  expect(screen.getByTestId("emergency-authorization-procedure-insurance")).toHaveTextContent("Mane Mutual · MM-4411 · 555-0123");
  expect(screen.getByTestId("emergency-authorization-procedure-alternate")).toHaveTextContent("Sam Rivers · 555-0177 · Sister");
  expect(screen.getByTestId("emergency-authorization-procedure-euthanasia")).toHaveTextContent("Permitted");
  expect(screen.getByTestId("emergency-authorization-procedure-reactions")).toHaveTextContent("Penicillin: hives.");
});

test("nothing stored and nothing authorized shows nothing; an unset record shows nothing", () => {
  const { container, rerender } = render(<ProceduresView data={{ set: true, authorized: false }} />);
  expect(container).toBeEmptyDOMElement();
  rerender(<ProceduresView data={{ set: false, ...ITEMS }} />);
  expect(container).toBeEmptyDOMElement();
});

test("a save sends every item while they are offered, and none otherwise", () => {
  const form = { authorized: true, max_amount: "2500", ...procedureForm(ITEMS) };
  const sent = withProcedures(form, true);
  expect(sent).toEqual(expect.objectContaining({ authorized: true, ...ITEMS }));
  const off = withProcedures(form, false);
  expect(PROCEDURE_KEYS.filter((k) => k in off)).toEqual([]);
  expect(off.authorized).toBe(true);
});

test("the form starts from the stored items, and from empty values when there are none", () => {
  expect(procedureForm(ITEMS)).toEqual(ITEMS);
  expect(procedureForm({})).toEqual({
    approvers: [], surgery_or_referral: "", euthanasia_if_unreachable: "", transport: "", drug_reactions: "",
    referral_hospital: { name: "", phone: "" }, insurance: { insurer: "", policy_number: "", emergency_phone: "" },
    alternate_contact: { name: "", phone: "", relationship: "" },
  });
});

test("the owner ticks who may approve and fills the items", () => {
  let form = { authorized: true, ...procedureForm({}) };
  const setForm = (next) => { form = next; rerender(<ProceduresFields form={form} setForm={setForm} disabled={false} />); };
  const { rerender } = render(<ProceduresFields form={form} setForm={setForm} disabled={false} />);
  expect(screen.getByText("Choose at least one before you save.")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("emergency-authorization-approver-trainers"));
  fireEvent.click(screen.getByTestId("emergency-authorization-approver-owner"));
  fireEvent.change(screen.getByTestId("emergency-authorization-surgery_or_referral"), { target: { value: "not_allowed" } });
  fireEvent.change(screen.getByTestId("emergency-authorization-insurance-policy_number"), { target: { value: "MM-4411" } });
  fireEvent.change(screen.getByTestId("emergency-authorization-drug_reactions"), { target: { value: "None known." } });
  expect(form.approvers.sort()).toEqual(["owner", "trainers"]);
  expect(form.surgery_or_referral).toBe("not_allowed");
  expect(form.insurance).toEqual({ insurer: "", policy_number: "MM-4411", emergency_phone: "" });
  expect(form.drug_reactions).toBe("None known.");
  expect(screen.queryByText("Choose at least one before you save.")).toBeNull();
  fireEvent.click(screen.getByTestId("emergency-authorization-approver-owner"));
  expect(form.approvers).toEqual(["trainers"]);
});
