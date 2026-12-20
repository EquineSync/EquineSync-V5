import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

import { api } from "../lib/api";
import FormsSignatures from "./FormsSignatures";

let mockRole;
let mockPlatformRole;
let mockActiveBarn;
let mockAuthorityListener;
jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "manager-1", barn_id: "barn-1", role: mockRole, platform_role: mockPlatformRole } }),
}));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  fmtDate: value => String(value || ""),
  activeBarn: { get: () => mockActiveBarn },
  subscribeAuthorityChanges: listener => {
    mockAuthorityListener = listener;
    return () => { mockAuthorityListener = null; };
  },
}));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../components/AgreementTextCard", () => () => null);

const subject = "member-1";
const reviewPath = id => `/paperwork-review/${id}`;
const review = {
  subject_user_id: subject,
  barn_id: "barn-1",
  as_of: "2026-12-04T12:00:00+00:00",
  subject_roles: ["horse_owner"],
  subject_age_known: true,
  subject_is_adult: true,
  review_aid: true,
  binding: false,
  effects: [],
  not_decided: ["eligibility", "signature"],
  uncertain: [],
  summary: { required: 3, matched: 1, gaps: 1, unsettled: 1, with_uncertainty: 1 },
  items: [
    {
      document_type: "boarding_facility_services_agreement",
      display_name: "Boarding agreement",
      template: { id: "boarding-template", version: 2 },
      finding: "match",
      reason: "completed_on_current_version",
      uncertain: ["agreement_term_not_recorded"],
      uncertainty_messages: { agreement_term_not_recorded: "Term not recorded." },
      sources: [
        { kind: "document_template", id: "boarding-template", version: 2 },
        { kind: "document_request", id: "boarding-request", template_id: "boarding-template", status: "completed" },
      ],
    },
    {
      document_type: "general_liability_waiver",
      display_name: "Liability waiver",
      template: { id: "waiver-template", version: 1 },
      finding: "gap",
      reason: "no_request",
      uncertain: [],
      sources: [{ kind: "document_template", id: "waiver-template", version: 1 }],
    },
    {
      document_type: "lesson_program_agreement",
      display_name: "Lesson agreement",
      template: { id: "lesson-template", version: 1 },
      finding: "unsettled",
      reason: "completed_on_template_of_unknown_version",
      uncertain: [],
      sources: [
        { kind: "document_template", id: "lesson-template", version: 1 },
        { kind: "document_request", id: "lesson-request", template_id: "historic-lesson-template", status: "completed" },
      ],
    },
  ],
};

function wire(readReview = async () => ({ data: review })) {
  api.get.mockImplementation(async url => {
    if (url.startsWith("/paperwork-review/")) return readReview(url);
    return { data: { document_types: {}, templates: [], requests: [], records: [] } };
  });
}

function requestReview(id) {
  fireEvent.change(screen.getByLabelText("Barn member user ID"), { target: { value: id } });
  fireEvent.click(screen.getByRole("button", { name: "Review paperwork" }));
}

beforeEach(() => {
  jest.clearAllMocks();
  mockRole = "barn_manager";
  mockPlatformRole = undefined;
  mockActiveBarn = null;
});

test("a manager reads the selected member's findings, uncertainty and source references in Forms & Signatures", async () => {
  wire();
  render(<FormsSignatures />);
  requestReview(subject);

  expect(await screen.findByRole("heading", { name: "Boarding agreement" })).toBeVisible();
  const panel = within(screen.getByRole("region", { name: "Paperwork Review" }));
  for (const text of ["Match", "Gap", "Unsettled", "Term not recorded."]) {
    expect(panel.getByText(text)).toBeVisible();
  }
  expect(panel.getByText(/boarding-template.*version 2/i)).toBeVisible();
  expect(panel.getByText(/boarding-request/)).toBeVisible();
  expect(panel.getByText(/no request/i)).toBeVisible();
  expect(api.get.mock.calls.filter(([url]) => url.startsWith("/paperwork-review/")).map(([url]) => url))
    .toEqual([reviewPath(subject)]);
  for (const method of [api.post, api.put, api.patch, api.delete]) {
    expect(method).not.toHaveBeenCalled();
  }
});

test("a review refusal does not leave another member's paperwork visible", async () => {
  wire(async url => {
    if (url === reviewPath(subject)) return { data: review };
    throw { response: { status: 404, data: { detail: "Not a current member of this barn" } } };
  });
  render(<FormsSignatures />);
  requestReview(subject);
  await screen.findByRole("heading", { name: "Boarding agreement" });
  requestReview("other-member");

  expect(await screen.findByRole("alert")).toHaveTextContent(/not a current member/i);
  expect(screen.queryByRole("heading", { name: "Boarding agreement" })).not.toBeInTheDocument();
});

test("an older response does not replace the newly selected member's review", async () => {
  let finishOld;
  wire(async url => {
    if (url === reviewPath(subject)) return new Promise(resolve => { finishOld = resolve; });
    return { data: { ...review, subject_user_id: "other-member", items: [{
      ...review.items[0], display_name: "Other member's waiver",
    }] } };
  });
  render(<FormsSignatures />);
  requestReview(subject);
  requestReview("other-member");
  await screen.findByRole("heading", { name: "Other member's waiver" });
  await act(async () => finishOld({ data: review }));

  expect(screen.getByRole("heading", { name: "Other member's waiver" })).toBeVisible();
  expect(screen.queryByRole("heading", { name: "Boarding agreement" })).not.toBeInTheDocument();
});

test("ordinary staff in Forms & Signatures do not get a Paperwork Review control", async () => {
  mockRole = "trainer";
  wire();
  render(<FormsSignatures />);

  expect(await screen.findByRole("heading", { name: "Forms & Signatures" })).toBeVisible();
  expect(screen.queryByRole("region", { name: "Paperwork Review" })).not.toBeInTheDocument();
  expect(api.get.mock.calls.some(([url]) => url.startsWith("/paperwork-review/"))).toBe(false);
});


test("the barn switch clears the review and discards an outstanding reply from the first barn", async () => {
  let finish;
  wire(async url => {
    if (url === reviewPath(subject)) return { data: review };
    return new Promise(resolve => { finish = resolve; });
  });
  render(<FormsSignatures />);
  requestReview(subject);
  await screen.findByRole("heading", { name: "Boarding agreement" });
  requestReview("later-member");

  act(() => {
    mockActiveBarn = "barn-2";
    mockAuthorityListener();
  });
  expect(screen.getByLabelText("Barn member user ID")).toHaveValue("");
  await act(async () => finish({ data: { ...review, subject_user_id: "later-member" } }));

  expect(screen.queryByRole("heading", { name: "Boarding agreement" })).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith(reviewPath("later-member"), {
    _expectedUser: "manager-1", _expectedBarn: "barn-1",
  });
});

test("a management access refusal stays visible without disclosing paperwork", async () => {
  wire(async () => { throw { response: { status: 403 } }; });
  render(<FormsSignatures />);
  requestReview(subject);

  expect(await screen.findByRole("alert")).toHaveTextContent(/can’t access paperwork review/i);
  expect(screen.queryByText(/boarding-request/)).not.toBeInTheDocument();
});

test("a response for a different member or barn is never rendered", async () => {
  wire(async () => ({ data: { ...review, barn_id: "another-barn" } }));
  render(<FormsSignatures />);
  requestReview(subject);

  expect(await screen.findByRole("alert")).toHaveTextContent(/could not be confirmed/i);
  expect(screen.queryByText(/boarding-request/)).not.toBeInTheDocument();
});

test("the absence messages apply to this review and the current template", async () => {
  wire(async () => ({ data: {
    ...review,
    items: [{
      ...review.items[1],
      sources: [...review.items[1].sources, {
        kind: "document_request", id: "older-request", template_id: "older-template", status: "draft",
      }],
    }],
  } }));
  render(<FormsSignatures />);
  requestReview(subject);
  expect(await screen.findByText("No request is on file for the current template.")).toBeVisible();
  expect(screen.getByText(/older-request/)).toBeVisible();

  wire(async () => ({ data: {
    ...review, items: [], uncertain: ["no_active_templates_in_barn"],
    summary: { required: 0, matched: 0, gaps: 0, unsettled: 0, with_uncertainty: 0 },
  } }));
  fireEvent.click(screen.getByRole("button", { name: "Review paperwork" }));
  expect(await screen.findByText("No active templates were found for this review.")).toBeVisible();
});

test("the review names the signed-text version and any superseded template versions", async () => {
  const term = {
    effective_from: "2025-10-01", effective_through: "2026-12-31", continuation: "none",
    status: "in_force", request_id: "boarding-request", version_id: "signed-text-v7",
  };
  wire(async () => ({ data: { ...review, items: [
    {
      ...review.items[0],
      agreement_term: term,
      uncertain: [],
      sources: [review.items[0].sources[0], {
        ...review.items[0].sources[1], agreement_term: term, provider_completion_evidence: "signed_copy_verified",
      }],
    },
    {
      ...review.items[1],
      reason: "completed_only_on_superseded_version",
      template: { id: "waiver-template", version: 3 },
      superseded_versions: [1, 2],
      sources: [{ kind: "document_template", id: "waiver-template", version: 3 }, {
        kind: "document_request", id: "old-waiver", status: "completed", template_id: "older-waiver-template",
      }],
    },
  ] } }));
  render(<FormsSignatures />);
  requestReview(subject);

  const boarding = (await screen.findByRole("heading", { name: "Boarding agreement" })).closest("article");
  const waiver = screen.getByRole("heading", { name: "Liability waiver" }).closest("article");
  expect(within(boarding).getAllByText(/Signed-text version signed-text-v7/)).toHaveLength(2);
  expect(within(waiver).getByText("Completed on template versions 1, 2.")).toBeVisible();
  expect(within(waiver).getByText(/waiver-template.*version 3/)).toBeVisible();
});

test("a platform-role change clears and reopens review for the same authorized manager", async () => {
  wire();
  const { rerender } = render(<FormsSignatures />);
  requestReview(subject);
  await screen.findByRole("heading", { name: "Boarding agreement" });

  mockPlatformRole = "support_admin";
  rerender(<FormsSignatures />);
  expect(screen.getByLabelText("Barn member user ID")).toHaveValue("");
  expect(screen.queryByRole("heading", { name: "Boarding agreement" })).not.toBeInTheDocument();

  wire(async () => ({ data: { ...review, items: [{ ...review.items[0], display_name: "Fresh boarding review" }] } }));
  requestReview(subject);
  expect(await screen.findByRole("heading", { name: "Fresh boarding review" })).toBeVisible();
});

test("the emergency vet authorization lists each horse the member owns with its own finding", async () => {
  // #1588: this form covers one horse in one ownership period.
  const vet = {
    document_type: "emergency_vet_authorization", display_name: "Emergency vet authorization",
    template: { id: "vet-template", version: 1 }, finding: "gap", reason: "form_from_an_earlier_ownership",
    uncertain: [], sources: [{ kind: "document_template", id: "vet-template", version: 1 }],
    horses: [
      { horse_id: "h1", horse_name: "Comet", finding: "match", reason: "completed_on_current_version", uncertain: [] },
      { horse_id: "h2", horse_name: "Dasher", finding: "gap", reason: "form_from_an_earlier_ownership", uncertain: [] },
      { horse_id: "h3", horse_name: "Echo", finding: "gap", reason: "form_names_no_horse", uncertain: [] },
    ],
  };
  wire(async () => ({ data: { ...review, items: [vet] } }));
  render(<FormsSignatures />);
  requestReview(subject);
  const horses = within(await screen.findByRole("list", { name: "Horses" }));
  const [comet, dasher, echo] = horses.getAllByRole("listitem").map(row => within(row));
  expect(comet.getByText("Comet")).toBeVisible();
  expect(comet.getByText("Match")).toBeVisible();
  expect(dasher.getByText("Gap")).toBeVisible();
  expect(dasher.getByText("The horse has changed owners since this was signed. Send a new one.")).toBeVisible();
  expect(echo.getByText("Signed before forms named a horse. Send a new one.")).toBeVisible();
});

test("a member who owns no horse here is told the form covers no horse", async () => {
  wire(async () => ({ data: { ...review, items: [{
    document_type: "emergency_vet_authorization", display_name: "Emergency vet authorization",
    template: { id: "vet-template", version: 1 }, finding: "unsettled", reason: "owns_no_horse_here",
    uncertain: [], sources: [{ kind: "document_template", id: "vet-template", version: 1 }], horses: [],
  }] } }));
  render(<FormsSignatures />);
  requestReview(subject);
  expect(await screen.findByText("The member owns no current horse at this barn, so this form covers no horse."))
    .toBeVisible();
  expect(screen.queryByRole("list", { name: "Horses" })).toBeNull();
});
