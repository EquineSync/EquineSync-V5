import { ownerRequestBody } from "./ownerRequestBody";

test("an appointment from the care ledger says it is for care", () => {
  expect(ownerRequestBody("appointment_request", "Farrier visit", "app")).toEqual({
    request_type: "appointment_request", message: "Farrier visit", preferred_contact: "app", service_type: "care",
  });
});

test.each(["question", "care_follow_up", "other"])("a %s carries no marker, which the server would refuse", (type) => {
  expect(ownerRequestBody(type, "Hello", "email")).toEqual({ request_type: type, message: "Hello", preferred_contact: "email" });
});
