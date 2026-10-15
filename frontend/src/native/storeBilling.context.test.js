import { api } from "../lib/api";
import { waitForStoreSubscription } from "./storeBilling";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
beforeEach(() => jest.clearAllMocks());

test("subscription confirmation does not read when its originating context is already closed", async () => {
  expect(await waitForStoreSubscription({ isCurrent: () => false })).toBeNull();
  expect(api.get).not.toHaveBeenCalled();
});

test("a late confirmation from a closed context is ignored and cannot start another poll", async () => {
  let current = true;
  let finish;
  api.get.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  const requestConfig = { _expectedUser: "old-adult", _expectedBarn: "old-barn" };
  const result = waitForStoreSubscription({ isCurrent: () => current, requestConfig });
  expect(api.get).toHaveBeenCalledWith("/subscriptions/me", requestConfig);
  current = false;
  finish({ data: { subscription: { billing_provider: "apple", status: "active", plan_tier_code: "starter_barn" } } });
  expect(await result).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(1);
});
