// #1587 PR 5b (IDENTITY_FEATURES=terms_hold): when the server refuses a request because the person hasn't agreed to the
// Terms, the API layer says so to the app (an event the gate listens for), so a session that started before the hold
// shows the agreement in place. Nothing reloads: the gate keeps the page underneath (TermsGate.test.jsx).
import { api } from "./api";
import { TERMS_HOLD_EVENT, TERMS_HOLD_REFUSAL } from "./termsHold";

const refusing = (status, detail) => jest.fn(async (config) => { throw { config, response: { status, data: { detail } } }; });
let heard;
const listen = () => { heard += 1; };
const realLocation = window.location;
let assign;

beforeEach(() => {
  heard = 0;
  window.addEventListener(TERMS_HOLD_EVENT, listen);
  assign = jest.fn();
  delete window.location;
  window.location = { pathname: "/dashboard", assign, reload: jest.fn() };
});
afterEach(() => {
  window.removeEventListener(TERMS_HOLD_EVENT, listen);
  window.location = realLocation;
});

test("a request the hold refuses tells the app once, and the caller still gets the refusal", async () => {
  await expect(api.get("/horses", { adapter: refusing(403, TERMS_HOLD_REFUSAL) })).rejects.toMatchObject({
    response: { status: 403, data: { detail: TERMS_HOLD_REFUSAL } } });
  expect(heard).toBe(1);
  expect(assign).not.toHaveBeenCalled();
  expect(window.location.reload).not.toHaveBeenCalled();
});

test("any other refusal is left to the page", async () => {
  await expect(api.get("/horses", { adapter: refusing(403, "Insufficient role") })).rejects.toBeTruthy();
  await expect(api.get("/horses", { adapter: refusing(403, { message: TERMS_HOLD_REFUSAL }) })).rejects.toBeTruthy();
  await expect(api.get("/horses", { adapter: refusing(409, TERMS_HOLD_REFUSAL) })).rejects.toBeTruthy();
  expect(heard).toBe(0);
});
