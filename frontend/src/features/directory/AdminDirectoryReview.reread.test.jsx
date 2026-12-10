// FF-27-R003, R005: after a 409 (or a decision's 404) the queue is read again, and that read's own answer decides
// what the notice says. Only a read that put the queue in place is called "read again". A read that failed says the
// queue could not be read again, beside the section's own "could not be loaded" line and its Try again; a read that
// says the directory is switched off leaves only the switched-off words.
// Refusal texts are the server's own (core/provider_directory.py, core/permissions.py).
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import AdminDirectoryReview from "./AdminDirectoryReview";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "admin-1", platform_role: "platform_admin" } }) }));
const mockConfig = { _expectedUser: "admin-1" };
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
const mockContext = { capture: mockCapture, requestConfig: mockConfig };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const QUEUE = "/admin/provider-directory/queue";
const MINE = "/directory/reviews/mine";
const version = {
  id: "plv_3", listing_id: "pls_1", provider_user_id: "p1", number: 3, status: "submitted", submitted_at: "2026-12-05T09:00:00+00:00",
  created_at: "2026-12-04T09:00:00+00:00", updated_at: "2026-12-04T09:00:00+00:00", decision: null,
  fields: { display_name: { value: "Avery Equine Vet", public: true }, phone: { value: "555-0100", public: false }, services: { value: ["Dentistry"], public: true } },
};
// The queue's second read, in the shapes it really fails in.
const FAILED_READS = [
  ["the connection is lost", () => Promise.reject(new Error("Network Error"))],
  ["the server fails (500)", () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } })],
  ["the reader's platform role is refused (403)", () => Promise.reject({ response: { status: 403, data: { detail: "Platform role required: platform_admin, super_admin, support_admin" } } })],
  ["the answer is not the queue", () => Promise.resolve({ data: "<!doctype html><title>Sign in</title>" })],
];
const OFF = () => Promise.reject({ response: { status: 404, data: { detail: "Not found" } } });
const NOT_READ = "The queue could not be read again, so what is listed may be out of date.";
const DECISION_409 = "The listing is restricted, withdrawn, or changed meanwhile; reload it.";
const TOOL_409 = "The listing changed. Reload it and try again.";

let secondRead;
const queueReads = () => api.get.mock.calls.filter(([url]) => url === QUEUE).length;
const fill = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));
beforeEach(() => {
  jest.clearAllMocks(); mockCurrent = true; secondRead = null;
  let reads = 0;
  api.get.mockImplementation((url) => {
    if (url === MINE) return Promise.resolve({ data: { items: [] } });
    if (url !== QUEUE) return Promise.reject({ response: { status: 404, data: { detail: "Not Found" } } });
    reads += 1;
    return reads === 1 ? Promise.resolve({ data: { items: [version] } }) : secondRead();
  });
});
// A decision the server refuses because the listing changed since the queue showed it.
const refusedDecision = async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: DECISION_409 } } });
  render(<AdminDirectoryReview />);
  fireEvent.click(await screen.findByTestId("admin-directory-row-plv_3"));
  fireEvent.click(screen.getByTestId("admin-directory-choose-publish"));
  fill("Reason (the provider sees this)", "Fine.");
  fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
};
// A restriction the server refuses the same way.
const refusedRestrict = async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: TOOL_409 } } });
  render(<AdminDirectoryReview />);
  fireEvent.change(await screen.findByLabelText("Listing id"), { target: { value: "pls_1" } });
  fireEvent.click(screen.getByTestId("admin-directory-tool-restrict"));
  fill("Reason (the provider doesn't see this)", "Why");
  fill("Notice (the provider sees this on their listing card)", "What they see");
  fireEvent.click(screen.getByTestId("admin-directory-tool-save"));
};

describe("a decision refused with 409", () => {
  test.each(FAILED_READS)("when the re-read fails because %s, the notice says the queue could not be read again", async (_, answer) => {
    secondRead = answer;
    await refusedDecision();
    const notice = await screen.findByTestId("admin-directory-decision-notice");
    expect(notice).toHaveTextContent(new RegExp(`^${DECISION_409.replace(/[.;,]/g, "\\$&")} ${NOT_READ.replace(/[.,]/g, "\\$&")}$`));
    expect(notice).not.toHaveTextContent("was read again");
    expect(queueReads()).toBe(2);
    expect(screen.getByTestId("admin-directory-failed")).toHaveTextContent("The queue could not be loaded. Try again");
    expect(screen.getByTestId("admin-directory-row-plv_3")).toBeInTheDocument();   // the old queue stays listed
    expect(screen.getByLabelText("Reason (the provider sees this)")).toHaveValue("");   // what was typed answered the old version
  });

  test("when the re-read brings the queue, the notice says it was read again", async () => {
    secondRead = () => Promise.resolve({ data: { items: [] } });
    await refusedDecision();
    expect(await screen.findByTestId("admin-directory-decision-notice")).toHaveTextContent(`${DECISION_409} The queue was read again.`);
    expect(screen.queryByTestId("admin-directory-failed")).toBeNull();
    expect(screen.getByTestId("admin-directory-empty")).toBeInTheDocument();
  });

  test("when the re-read says the directory is switched off, only the switched-off words show", async () => {
    secondRead = OFF;
    await refusedDecision();
    expect(await screen.findByTestId("admin-directory-off")).toHaveTextContent("The provider directory is switched off in this environment.");
    expect(screen.queryByTestId("admin-directory-decision-notice")).toBeNull();
    expect(document.body).not.toHaveTextContent("read again");
  });

  test("after a failed re-read, Try again that reads the queue makes the notice say it was read again", async () => {
    let fail = true;
    secondRead = () => (fail ? Promise.reject(new Error("Network Error")) : Promise.resolve({ data: { items: [] } }));
    await refusedDecision();
    expect(await screen.findByTestId("admin-directory-decision-notice")).toHaveTextContent(`${DECISION_409} ${NOT_READ}`);
    fail = false;
    fireEvent.click(screen.getByText("Try again"));
    await waitFor(() => expect(screen.queryByTestId("admin-directory-failed")).toBeNull());
    const notice = screen.getByTestId("admin-directory-decision-notice");
    expect(notice).toHaveTextContent(`${DECISION_409} The queue was read again.`);
    expect(notice).not.toHaveTextContent("could not be read again");
    expect(queueReads()).toBe(3);
  });

  test("after a failed re-read, Try again that fails too leaves the notice as it was", async () => {
    secondRead = () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } });
    await refusedDecision();
    expect(await screen.findByTestId("admin-directory-decision-notice")).toHaveTextContent(`${DECISION_409} ${NOT_READ}`);
    fireEvent.click(screen.getByText("Try again"));
    await waitFor(() => expect(queueReads()).toBe(3));
    await settle();
    expect(screen.getByTestId("admin-directory-decision-notice")).toHaveTextContent(`${DECISION_409} ${NOT_READ}`);
    expect(screen.getByTestId("admin-directory-failed")).toBeInTheDocument();
  });
});

describe("a restriction refused with 409", () => {
  test.each(FAILED_READS)("when the re-read fails because %s, the notice says the queue could not be read again", async (_, answer) => {
    secondRead = answer;
    await refusedRestrict();
    const notice = await screen.findByTestId("admin-directory-tool-notice");
    expect(notice).toHaveTextContent(`${TOOL_409} Nothing was changed. ${NOT_READ}`);
    expect(notice).not.toHaveTextContent("was read again");
    expect(queueReads()).toBe(2);
    expect(screen.getByTestId("admin-directory-failed")).toBeInTheDocument();
    expect(screen.queryByTestId("admin-directory-restrict-form")).toBeNull();   // the form goes, as it does when the queue is read
  });

  test("when the re-read brings the queue, the notice says it was read again", async () => {
    secondRead = () => Promise.resolve({ data: { items: [version] } });
    await refusedRestrict();
    expect(await screen.findByTestId("admin-directory-tool-notice")).toHaveTextContent(`${TOOL_409} Nothing was changed; the queue was read again.`);
    expect(screen.queryByTestId("admin-directory-failed")).toBeNull();
  });

  test("when the re-read says the directory is switched off, only the switched-off words show", async () => {
    secondRead = OFF;
    await refusedRestrict();
    expect(await screen.findByTestId("admin-directory-off")).toBeInTheDocument();
    expect(screen.queryByTestId("admin-directory-tool-notice")).toBeNull();
    expect(document.body).not.toHaveTextContent("read again");
  });

  test("after a failed re-read, Try again that reads the queue makes the notice say it was read again", async () => {
    let fail = true;
    secondRead = () => (fail ? Promise.reject(new Error("Network Error")) : Promise.resolve({ data: { items: [version] } }));
    await refusedRestrict();
    expect(await screen.findByTestId("admin-directory-tool-notice")).toHaveTextContent(`${TOOL_409} Nothing was changed. ${NOT_READ}`);
    fail = false;
    fireEvent.click(screen.getByText("Try again"));
    await waitFor(() => expect(screen.queryByTestId("admin-directory-failed")).toBeNull());
    const notice = screen.getByTestId("admin-directory-tool-notice");
    expect(notice).toHaveTextContent(`${TOOL_409} Nothing was changed; the queue was read again.`);
    expect(notice).not.toHaveTextContent("could not be read again");
  });
});

describe.each([
  ["a decision", () => refusedDecision(), "admin-directory-decision-notice", `${DECISION_409} The queue was read again.`],
  ["a restriction", () => refusedRestrict(), "admin-directory-tool-notice", `${TOOL_409} Nothing was changed; the queue was read again.`],
])("the re-read after %s refused with 409, while it is still out", (_, refusedStep, noticeId, onceRead) => {
  let answer;
  beforeEach(async () => {
    secondRead = () => new Promise((resolve) => { answer = resolve; });
    await refusedStep();
    await waitFor(() => expect(queueReads()).toBe(2));
    await settle();
  });

  test("nothing is said about it until it has answered", async () => {
    expect(screen.queryByTestId(noticeId)).toBeNull();
    await act(async () => { answer({ data: { items: [version] } }); });
    expect(await screen.findByTestId(noticeId)).toHaveTextContent(onceRead);
  });

  test("an answer that comes after the sign-in changed says nothing", async () => {
    mockCurrent = false;
    await act(async () => { answer({ data: { items: [version] } }); });
    await settle();
    expect(screen.queryByTestId(noticeId)).toBeNull();
  });
});

test("a notice that is not about a re-read is shown as the server worded it, whatever the queue's last read", async () => {
  // core/permissions.py: a refusal that changed nothing and reads nothing again.
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "Platform role required: platform_admin, super_admin" } } });
  secondRead = () => Promise.reject(new Error("Network Error"));
  render(<AdminDirectoryReview />);
  fireEvent.click(await screen.findByTestId("admin-directory-row-plv_3"));
  fireEvent.click(screen.getByTestId("admin-directory-choose-publish"));
  fill("Reason (the provider sees this)", "Fine.");
  fireEvent.click(screen.getByTestId("admin-directory-decision-save"));
  const notice = await screen.findByTestId("admin-directory-decision-notice");
  expect(notice).toHaveTextContent(/^Platform role required: platform_admin, super_admin$/);
  expect(queueReads()).toBe(1);
});
