import { redirectToLoginAfterExpiry } from "./loginReturn";

const browserAt = (path, state = { idx: 3, key: "existing-location", usr: { unrelated: "old" } }) => {
  const url = new URL(path, "https://equinesync.invalid");
  return {
    location: { pathname: url.pathname, search: url.search, hash: url.hash, reload: jest.fn(), assign: jest.fn() },
    history: { state, replaceState: jest.fn() },
  };
};

test("expired-session reload retains exact destination in router history, with a plain login URL", () => {
  const path = "/my-bills?invoice_id=opaque%2Fbill&facility_id=barn-a#invoice";
  const browser = browserAt(path);
  redirectToLoginAfterExpiry(browser);
  expect(browser.history.replaceState).toHaveBeenCalledWith({ idx: 3, key: "existing-location", usr: { returnTo: path } }, "", "/login");
  expect(browser.location.reload).toHaveBeenCalledTimes(1);
  expect(browser.location.assign).not.toHaveBeenCalled();
  // This is React Router's reload contract: the next location.state is usr.
  const retainedState = browser.history.replaceState.mock.calls[0][0];
  expect(retainedState.usr).toEqual({ returnTo: path });
});

test.each(["/login", "/login?reason=expired", "/LOGIN/mfa", "/admin/portal/login"])("does not reload an existing authentication page: %s", (path) => {
  const browser = browserAt(path);
  redirectToLoginAfterExpiry(browser);
  expect(browser.history.replaceState).not.toHaveBeenCalled();
  expect(browser.location.reload).not.toHaveBeenCalled();
  expect(browser.location.assign).not.toHaveBeenCalled();
});

test.each(["/api/private", "/%2f%2fevil.example", "/reset-password?token=do-not-retain"])("does not retain an unsafe/authentication destination: %s", (path) => {
  const browser = browserAt(path);
  redirectToLoginAfterExpiry(browser);
  expect(browser.history.replaceState).toHaveBeenCalledWith({ idx: 3, key: "existing-location", usr: null }, "", "/login");
});

test("history failure falls back to plain login without putting a target in its URL", () => {
  const browser = browserAt("/my-bills?invoice_id=opaque");
  browser.history.replaceState.mockImplementation(() => { throw new Error("history unavailable"); });
  redirectToLoginAfterExpiry(browser);
  expect(browser.location.assign).toHaveBeenCalledWith("/login");
  expect(browser.location.reload).not.toHaveBeenCalled();
});

test("a reason for the sign-in page rides in router state beside the return target (founder answer 13)", () => {
  const path = "/my-lessons";
  const browser = browserAt(path);
  redirectToLoginAfterExpiry(browser, { notice: "This account is managed by your parent or guardian. Ask them to sign in to EquineSync." });
  expect(browser.history.replaceState.mock.calls[0][0].usr).toEqual({
    returnTo: path, notice: "This account is managed by your parent or guardian. Ask them to sign in to EquineSync.",
  });
});
