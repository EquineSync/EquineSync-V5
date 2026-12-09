// FF-45-R005: the person's testimonial consents on Settings, against the shapes GET /me/testimonial-consents and
// POST /me/testimonial-consents/{id}/sign|decline|revoke return (core/testimonial_consents.py _party_view).
import React from "react";
import fs from "fs";
import path from "path";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import TestimonialConsentsCard from "./TestimonialConsentsCard";
import { api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() },
  activeBarn: { get: () => null },
  fmtDate: (s) => (s ? String(s).slice(0, 10) : "—"),
}));
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));

const LIST = "/me/testimonial-consents";
const config = { _expectedUser: "u-rider", _expectedBarn: "barn-1" };
const item = (over = {}) => ({
  id: "tcs_1", subject_name: "Ada Rider", testimonial: "Best barn in the county.", media: ["photo", "quote"],
  channels: ["site"], audience: "Prospective boarders", ends_on: "2027-12-31", incentive: { type: "none", disclosure: null },
  terms_hash: "h".repeat(64), status: "requested", created_at: "2026-12-01T00:00:00+00:00",
  your_role: "subject", your_mark: null, other_party_signed: false, ...over,
});
const serve = (items) => api.get.mockResolvedValue({ data: { items } });
const refused = (status, detail) => Object.assign(new Error(detail || "refused"), { response: { status, data: detail ? { detail } : {} } });
const settle = async () => { await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); }); };
const show = (entry = "/settings") => render(<MemoryRouter initialEntries={[entry]}><TestimonialConsentsCard /></MemoryRouter>);
const typeName = (value) => fireEvent.change(screen.getByLabelText(/Type your name/), { target: { value } });

beforeEach(() => {
  jest.clearAllMocks(); api.get.mockReset(); api.post.mockReset();
  mockUser = { id: "u-rider", role: "rider", barn_id: "barn-1" };
});

describe("switch and reads", () => {
  test("switched off (404), refused, failing or unreachable: nothing at all shows", async () => {
    for (const failure of [refused(404, "Not found"), refused(403), refused(500), new Error("Network Error")]) {
      api.get.mockRejectedValueOnce(failure);
      const { container, unmount } = show();
      await waitFor(() => expect(api.get).toHaveBeenCalledWith(LIST, config));
      await settle();
      expect(container).toBeEmptyDOMElement();
      unmount();
    }
  });

  test("nothing asked of this person: no card", async () => {
    serve([]);
    const { container } = show();
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

  test("shows the exact terms with words for every value, and a status in words", async () => {
    serve([item({ incentive: { type: "non_monetary", disclosure: "A barn sweatshirt" } })]);
    show();
    const card = await screen.findByTestId("testimonial-consents-card");
    expect(card).toHaveAttribute("id", "testimonial-consents");
    expect(card).toHaveTextContent("Best barn in the county.");
    expect(card).toHaveTextContent("Photo, Written quote");
    expect(card).toHaveTextContent("Website");
    expect(card).toHaveTextContent("Prospective boarders");
    expect(card).toHaveTextContent("2027-12-31");
    expect(card).toHaveTextContent("Non-monetary: A barn sweatshirt");
    expect(screen.getByTestId("testimonial-consent-status-tcs_1")).toHaveTextContent("Waiting for a signature");
    expect(card).toHaveTextContent("It is in force only once the person it's about has signed it and, for a minor, one guardian has also authorized it. It can be revoked at any time.");
    expect(card).toHaveTextContent("No payment or credit can be offered for a testimonial.");
    expect(card).toHaveTextContent("Nothing is published from this page.");
  });
});

describe("signing", () => {
  test("sends the shown terms and the trimmed name once, however often it is clicked, then shows the answer", async () => {
    serve([item()]);
    let finish;
    api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    show();
    await screen.findByTestId("testimonial-consents-card");
    const submit = screen.getByTestId("testimonial-consent-sign-submit-tcs_1");
    expect(submit).toBeDisabled();
    typeName("  Ada Rider  ");
    fireEvent.click(submit);
    fireEvent.click(submit);
    fireEvent.submit(screen.getByTestId("testimonial-consent-sign-tcs_1"));
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenCalledWith(`${LIST}/tcs_1/sign`, { terms_hash: "h".repeat(64), typed_name: "Ada Rider" }, config);
    await act(async () => { finish({ data: item({ status: "active", your_mark: { typed_name: "Ada Rider", at: "2026-12-09T10:00:00+00:00" } }) }); });
    expect(toast.success).toHaveBeenCalledWith("Signed. It is active now.");
    expect(screen.getByTestId("testimonial-consent-status-tcs_1")).toHaveTextContent("Active");
    expect(screen.getByTestId("testimonial-consent-mark-tcs_1")).toHaveTextContent('You signed as "Ada Rider" on 2026-12-09.');
    expect(screen.queryByTestId("testimonial-consent-sign-tcs_1")).toBeNull();
    expect(screen.getByTestId("testimonial-consent-revoke-tcs_1")).toBeInTheDocument();
  });

  test.each([
    [409, "These are not the terms on record. Reload them and sign again.", true],
    [409, "Only a consent waiting for a signature can be signed.", true],
    [422, "typed_name is at most 200 characters.", false],
    [404, "Consent not found", true],
  ])("a %i refusal shows the server's own words: %s", async (status, detail, reloads) => {
    serve([item()]);
    api.post.mockRejectedValueOnce(refused(status, detail));
    show();
    await screen.findByTestId("testimonial-consents-card");
    typeName("Ada");
    fireEvent.click(screen.getByTestId("testimonial-consent-sign-submit-tcs_1"));
    expect(await screen.findByTestId("testimonial-consent-notice-tcs_1")).toHaveTextContent(detail);
    expect(toast.success).not.toHaveBeenCalled();
    expect(api.get).toHaveBeenCalledTimes(reloads ? 2 : 1);
    // The gate opens again after a refusal.
    expect(screen.getByTestId("testimonial-consent-sign-submit-tcs_1")).not.toBeDisabled();
  });

  test("switched off since it showed: the sign's 404 reloads, and the reload's 404 leaves nothing shown", async () => {
    // The routes' switch answers 404 "Not found" (routes/testimonial_consents.py _enabled), to the write and the reload.
    api.get.mockResolvedValueOnce({ data: { items: [item()] } }).mockRejectedValueOnce(refused(404, "Not found"));
    api.post.mockRejectedValueOnce(refused(404, "Not found"));
    const { container } = show();
    await screen.findByTestId("testimonial-consents-card");
    typeName("Ada");
    fireEvent.click(screen.getByTestId("testimonial-consent-sign-submit-tcs_1"));
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

  test("no answer: says it may or may not have saved and reloads, never sends again by itself", async () => {
    serve([item()]);
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    show();
    await screen.findByTestId("testimonial-consents-card");
    typeName("Ada");
    fireEvent.click(screen.getByTestId("testimonial-consent-sign-submit-tcs_1"));
    expect(await screen.findByTestId("testimonial-consent-notice-tcs_1")).toHaveTextContent("We couldn't confirm whether that was saved.");
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

describe("declining and revoking", () => {
  test("decline asks first, says it is final, and sends no reason when none is given", async () => {
    serve([item()]);
    api.post.mockResolvedValueOnce({ data: item({ status: "declined" }) });
    show();
    fireEvent.click(await screen.findByTestId("testimonial-consent-decline-tcs_1"));
    expect(api.post).not.toHaveBeenCalled();
    expect(screen.getByTestId("testimonial-consent-confirm-tcs_1")).toHaveTextContent("Declining is final for this request");
    fireEvent.click(screen.getByTestId("testimonial-consent-confirm-submit-tcs_1"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Declined."));
    expect(api.post).toHaveBeenCalledWith(`${LIST}/tcs_1/decline`, { reason: null }, config);
    expect(screen.getByTestId("testimonial-consent-status-tcs_1")).toHaveTextContent("Declined");
    expect(screen.queryByTestId("testimonial-consent-sign-tcs_1")).toBeNull();
    expect(screen.queryByTestId("testimonial-consent-revoke-tcs_1")).toBeNull();
  });

  test("keep it closes the question without sending", async () => {
    serve([item()]);
    show();
    fireEvent.click(await screen.findByTestId("testimonial-consent-decline-tcs_1"));
    fireEvent.click(screen.getByText("Keep it"));
    expect(screen.queryByTestId("testimonial-consent-confirm-tcs_1")).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("an active consent can be revoked with a trimmed reason, once", async () => {
    serve([item({ status: "active", your_mark: { typed_name: "Ada", at: "2026-12-02T00:00:00+00:00" } })]);
    let finish;
    api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    show();
    fireEvent.click(await screen.findByTestId("testimonial-consent-revoke-tcs_1"));
    expect(screen.getByTestId("testimonial-consent-confirm-tcs_1")).toHaveTextContent(
      "Revoking ends this consent, whoever has signed it. It is final: it can't be signed again.");
    fireEvent.change(screen.getByLabelText(/Reason/), { target: { value: "  Moved barns  " } });
    const confirm = screen.getByTestId("testimonial-consent-confirm-submit-tcs_1");
    // Both clicks land before React re-renders, so the button is still enabled: only the handler's gate stops the second.
    act(() => { fireEvent.click(confirm); expect(confirm).toBeEnabled(); fireEvent.click(confirm); });
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenCalledWith(`${LIST}/tcs_1/revoke`, { reason: "Moved barns" }, config);
    await act(async () => { finish({ data: item({ status: "revoked" }) }); });
    expect(toast.success).toHaveBeenCalledWith("Revoked.");
    expect(screen.getByTestId("testimonial-consent-status-tcs_1")).toHaveTextContent("Revoked");
  });

  test("a 409 on revoke shows the server's words and reloads", async () => {
    serve([item({ status: "active", your_mark: { typed_name: "Ada", at: "2026-12-02T00:00:00+00:00" } })]);
    api.post.mockRejectedValueOnce(refused(409, "This consent is not in force or waiting."));
    show();
    fireEvent.click(await screen.findByTestId("testimonial-consent-revoke-tcs_1"));
    fireEvent.click(screen.getByTestId("testimonial-consent-confirm-submit-tcs_1"));
    expect(await screen.findByTestId("testimonial-consent-notice-tcs_1")).toHaveTextContent("This consent is not in force or waiting.");
    expect(api.get).toHaveBeenCalledTimes(2);
  });
});

describe("minors", () => {
  test("a guardian sees whose it is, the rule, that other guardians are told, and authorizes rather than signs", async () => {
    serve([item({ your_role: "guardian", subject_name: "Sam Junior", other_party_signed: true })]);
    show();
    await screen.findByTestId("testimonial-consents-card");
    expect(screen.getByText("Sam Junior's testimonial")).toBeInTheDocument();
    const rule = screen.getByTestId("testimonial-consent-minor-tcs_1");
    expect(rule).toHaveTextContent("only with the minor's own signature and one guardian's authorization");
    expect(rule).toHaveTextContent("Only a guardian with media-release permission for Sam Junior can authorize it");
    expect(rule).toHaveTextContent("any of Sam Junior's current guardians can decline or revoke it");
    expect(screen.getByText("Sam Junior has signed.")).toBeInTheDocument();
    expect(screen.getByTestId("testimonial-consent-sign-tcs_1")).toHaveTextContent("other guardians get a notice in EquineSync when you authorize it; it doesn't name you.");
    expect(screen.getByTestId("testimonial-consent-sign-submit-tcs_1")).toHaveTextContent("Authorize");
  });

  test("a second guardian, who can't see the first one's authorization, keeps Authorize and is told the server's 409", async () => {
    serve([item({ your_role: "guardian", subject_name: "Sam Junior" })]);
    api.post.mockRejectedValueOnce(refused(409, "Another guardian has already authorized this."));
    show();
    await screen.findByTestId("testimonial-consents-card");
    typeName("Lee Guardian");
    fireEvent.click(screen.getByTestId("testimonial-consent-sign-submit-tcs_1"));
    expect(await screen.findByTestId("testimonial-consent-notice-tcs_1")).toHaveTextContent("Another guardian has already authorized this.");
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("testimonial-consent-sign-submit-tcs_1")).toHaveTextContent("Authorize");
  });

  test("a guardian can revoke a waiting request, as the notice they get says, and it is sent as a revoke", async () => {
    serve([item({ your_role: "guardian", subject_name: "Sam Junior" })]);
    api.post.mockResolvedValueOnce({ data: item({ your_role: "guardian", subject_name: "Sam Junior", status: "revoked" }) });
    show();
    fireEvent.click(await screen.findByTestId("testimonial-consent-revoke-tcs_1"));
    expect(screen.getByTestId("testimonial-consent-confirm-tcs_1")).toHaveTextContent("Revoking ends this consent, whoever has signed it.");
    fireEvent.click(screen.getByTestId("testimonial-consent-confirm-submit-tcs_1"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Revoked."));
    expect(api.post).toHaveBeenCalledWith(`${LIST}/tcs_1/revoke`, { reason: null }, config);
  });

  test("the person is offered Revoke on a waiting request only once someone has signed it", async () => {
    serve([item(), item({ id: "tcs_2", other_party_signed: true })]);
    show();
    await screen.findByTestId("testimonial-consents-card");
    expect(screen.queryByTestId("testimonial-consent-revoke-tcs_1")).toBeNull();
    expect(screen.getByTestId("testimonial-consent-decline-tcs_1")).toBeInTheDocument();
    expect(screen.getByText("A guardian has authorized it.")).toBeInTheDocument();
    expect(screen.getByTestId("testimonial-consent-revoke-tcs_2")).toBeInTheDocument();
  });

  test("a guardian without media-release standing is refused in the server's words", async () => {
    const detail = "You can decline or revoke this; authorizing marketing use needs media-release authority for this child.";
    serve([item({ your_role: "guardian", subject_name: "Sam Junior" })]);
    api.post.mockRejectedValueOnce(refused(403, detail));
    show();
    await screen.findByTestId("testimonial-consents-card");
    typeName("Pat Guardian");
    fireEvent.click(screen.getByTestId("testimonial-consent-sign-submit-tcs_1"));
    expect(await screen.findByTestId("testimonial-consent-notice-tcs_1")).toHaveTextContent(detail);
    // Declining stays open to them.
    expect(screen.getByTestId("testimonial-consent-decline-tcs_1")).toBeInTheDocument();
  });

  test("a minor who signed sees it is not active until a guardian authorizes, and can revoke", async () => {
    serve([item({ your_mark: { typed_name: "Sam", at: "2026-12-03T00:00:00+00:00" } })]);
    show();
    const mark = await screen.findByTestId("testimonial-consent-mark-tcs_1");
    expect(mark).toHaveTextContent("It isn't active yet. A minor's testimonial needs both the minor's signature and a guardian's authorization.");
    expect(screen.queryByTestId("testimonial-consent-sign-tcs_1")).toBeNull();
    expect(screen.getByTestId("testimonial-consent-revoke-tcs_1")).toBeInTheDocument();
  });

  test("a guardian's authorization with the minor still to sign is not called active", async () => {
    serve([item({ your_role: "guardian", subject_name: "Sam Junior" })]);
    api.post.mockResolvedValueOnce({ data: item({ your_role: "guardian", subject_name: "Sam Junior", your_mark: { typed_name: "Pat", at: "2026-12-09T00:00:00+00:00" } }) });
    show();
    await screen.findByTestId("testimonial-consents-card");
    typeName("Pat");
    fireEvent.click(screen.getByTestId("testimonial-consent-sign-submit-tcs_1"));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith("Authorized."));
    expect(screen.getByTestId("testimonial-consent-mark-tcs_1")).toHaveTextContent('You authorized as "Pat"');
    expect(screen.getByTestId("testimonial-consent-status-tcs_1")).toHaveTextContent("Waiting for a signature");
  });
});

describe("late answers", () => {
  test("a list that answers after the session is sealed shows nothing", async () => {
    let finish;
    api.get.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    const { container } = show();
    await act(async () => { await sealRecovery(); });
    await act(async () => { finish({ data: { items: [item()] } }); });
    expect(container).toBeEmptyDOMElement();
  });

  test("a seal clears what was shown, and a write that answers afterwards changes nothing", async () => {
    serve([item()]);
    let finish;
    api.post.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    const { container } = show();
    await screen.findByTestId("testimonial-consents-card");
    typeName("Ada");
    fireEvent.click(screen.getByTestId("testimonial-consent-sign-submit-tcs_1"));
    await act(async () => { await sealRecovery(); });
    expect(container).toBeEmptyDOMElement();
    await act(async () => { finish({ data: item({ status: "active" }) }); });
    expect(container).toBeEmptyDOMElement();
    expect(toast.success).not.toHaveBeenCalled();
    expect(api.get).toHaveBeenCalledTimes(1);
  });

  test("a write refused after a seal neither reloads nor shows anything", async () => {
    serve([item()]);
    let fail;
    api.post.mockReturnValueOnce(new Promise((resolve, reject) => { fail = reject; }));
    const { container } = show();
    await screen.findByTestId("testimonial-consents-card");
    typeName("Ada");
    fireEvent.click(screen.getByTestId("testimonial-consent-sign-submit-tcs_1"));
    await act(async () => { await sealRecovery(); });
    expect(container).toBeEmptyDOMElement();
    await act(async () => { fail(refused(409, "Only a consent waiting for a signature can be signed.")); });
    expect(container).toBeEmptyDOMElement();
    expect(api.get).toHaveBeenCalledTimes(1);
  });
});

describe("identity", () => {
  test("a change of role mounts a fresh card that reads again, instead of a locked, empty one", async () => {
    serve([item()]);
    const { rerender } = show();
    await screen.findByTestId("testimonial-consents-card");
    mockUser = { ...mockUser, role: "parent" };
    rerender(<MemoryRouter initialEntries={["/settings"]}><TestimonialConsentsCard /></MemoryRouter>);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    expect(await screen.findByTestId("testimonial-consents-card")).toBeInTheDocument();
  });

  test("so does a change of platform role", async () => {
    serve([item()]);
    const { rerender } = show();
    await screen.findByTestId("testimonial-consents-card");
    mockUser = { ...mockUser, platform_role: "support_admin" };
    rerender(<MemoryRouter initialEntries={["/settings"]}><TestimonialConsentsCard /></MemoryRouter>);
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    expect(await screen.findByTestId("testimonial-consents-card")).toBeInTheDocument();
  });
});

describe("where it is reached from", () => {
  test("the bell notice's link lands on this card", async () => {
    serve([item()]);
    const scrollIntoView = jest.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    show("/settings#testimonial-consents");
    await screen.findByTestId("testimonial-consents-card");
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled());
    delete Element.prototype.scrollIntoView;
  });

  test("Settings renders the card, and App.js sends the notice's /me/testimonial-consents link to it", () => {
    const settings = fs.readFileSync(path.join(__dirname, "..", "pages", "Settings.jsx"), "utf8");
    expect(settings).toMatch(/import TestimonialConsentsCard from "\.\.\/components\/TestimonialConsentsCard";/);
    expect(settings).toMatch(/<TestimonialConsentsCard className="mt-6" \/>/);
    const app = fs.readFileSync(path.join(__dirname, "..", "App.js"), "utf8");
    expect(app).toContain('<Route path="/me/testimonial-consents" element={<Navigate to="/settings#testimonial-consents" replace />} />');
    const paths = fs.readFileSync(path.join(__dirname, "..", "lib", "paymentGatePaths.js"), "utf8");
    expect(paths).toMatch(/"\/settings"/);
  });
});
