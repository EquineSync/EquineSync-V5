import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import HorseProfile from "./HorseProfile";
import { api } from "../lib/api";
import { putToIntent } from "../lib/uploads";
import { preparePhoto } from "../lib/photoPrepare";

// FU-HLC-01 slice 1: the profile card's photo on the page. Without the server's photo block (the switch off) the
// card is as it was; a save that finishes after another horse was opened changes nothing on that horse's page.
let mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => null },
  fmtDate: (v) => String(v),
  money: (v) => String(v),
}));
jest.mock("../lib/uploads", () => ({ putToIntent: jest.fn() }));
jest.mock("../lib/photoPrepare", () => ({ preparePhoto: jest.fn() }));
// Child panels read their own data; stub them so these tests cover only the page's reads.
const stub = (name) => () => <div data-testid={`stub-${name}`} />;
jest.mock("../components/TackSetupsCard", () => ({ TackSetupsCard: stub("tack") }));
jest.mock("../components/EquipmentComparisonCard", () => stub("equipment"));
jest.mock("../components/TackRecommendationsCard", () => ({ TrainerTackCard: stub("trainer-tack") }));
jest.mock("../components/RecurringSuppliesCard", () => ({ StaffSuppliesCard: stub("supplies") }));
jest.mock("./HorseStays", () => ({ ArrivalEntryLink: stub("arrival") }));
jest.mock("../components/BackLink", () => stub("back"));
jest.mock("../components/CuratedTimeline", () => stub("timeline"));
jest.mock("../components/HorseOwnerUpdates", () => stub("updates"));
jest.mock("../components/LeaseeGrantsPanel", () => stub("leasee"));
jest.mock("../components/HorseLedgerAccessPanel", () => stub("ledger"));
jest.mock("../components/HorseRelationshipsPanel", () => stub("relationships"));
jest.mock("../components/StallRestPanel", () => stub("stall-rest"));
jest.mock("../components/HorseFeedPanel", () => stub("feed"));
jest.mock("../components/HorseIdentityPanel", () => stub("identity"));
jest.mock("./CareLedgerTab", () => stub("care-ledger"));
jest.mock("../components/ContextualAssistantAvailability", () => stub("assistant"));
jest.mock("../components/LifeEventsPanel", () => stub("life-events"));

const STATEMENT = { key: "no_person_v1", text: "No person can be recognised in this photo." };
const horse = (id, name, over = {}) => ({ id, name, discipline: "Hunter", status: "active", breed: "TB", age: 9, color: "bay",
  height_hands: 16, ...over });
const BLOCK = { source: "none", kind: null, media_id: null, width: null, height: null, uploaded_at: null, can_edit: true,
  statement: STATEMENT };

const serve = (horses) => api.get.mockImplementation(async (url) => {
  const id = Object.keys(horses).find((key) => url === `/horses/${key}`);
  return { data: id ? horses[id]() : [] };
});
const mount = (at = "/horses/h-1") => render(
  <MemoryRouter initialEntries={[at]}>
    <Link to="/horses/h-2">Open Dancer</Link>
    <Routes><Route path="/horses/:id" element={<HorseProfile />} /></Routes>
  </MemoryRouter>,
);

beforeEach(() => {
  mockUser = { id: "mgr-1", role: "barn_manager", barn_id: "barn-a" };
  api.get.mockReset();
  api.post.mockReset();
  putToIntent.mockReset();
  preparePhoto.mockImplementation(async () => ({
    display: { blob: { size: 1234 }, width: 1600, height: 1200 },
    thumb: { blob: { size: 321 }, width: 640, height: 480 },
  }));
  URL.createObjectURL = jest.fn(() => "blob:preview");
  URL.revokeObjectURL = jest.fn();
});

test("without a photo block the profile card's photo is the same markup as before", async () => {
  serve({ "h-1": () => horse("h-1", "Bella", { photo_url: "https://typed/bella.jpg" }) });
  mount();
  const img = await screen.findByAltText("Bella");
  const before = render(<div className="aspect-[4/3]"><img src="https://typed/bella.jpg" alt="Bella" className="w-full h-full object-cover" /></div>);
  expect(img.parentElement.outerHTML).toBe(before.container.innerHTML);
  expect(screen.queryByTestId("horse-photo-control")).not.toBeInTheDocument();
});

test("with a block for an editor the card offers the control", async () => {
  serve({ "h-1": () => horse("h-1", "Bella", { photo_url: null, photo: BLOCK }) });
  mount();
  expect(await screen.findByRole("button", { name: "Add photo" })).toBeInTheDocument();
  expect(screen.getByRole("img", { name: "No photo of Bella" })).toBeInTheDocument();
});

test("a save reads the horse again, so the card shows the saved photo and offers to replace it", async () => {
  let saved = false;
  serve({ "h-1": () => horse("h-1", "Bella", saved
    ? { photo_url: "https://store/new", photo: { ...BLOCK, source: "uploaded", kind: "image", media_id: "m-1" } }
    : { photo_url: null, photo: BLOCK }) });
  api.post.mockImplementation(async (url) => {
    if (url.endsWith("/upload-intent")) return { data: { media_id: "m-1", uploads: { display: {}, thumb: {} } } };
    saved = true;
    return { data: { photo: {} } };
  });
  mount();
  await screen.findByRole("button", { name: "Add photo" });
  fireEvent.change(screen.getByTestId("horse-photo-file"), { target: { files: [new File(["x"], "a.jpg")] } });
  fireEvent.click(await screen.findByRole("checkbox", { name: STATEMENT.text }));
  fireEvent.click(screen.getByRole("button", { name: "Save photo" }));
  expect(await screen.findByRole("button", { name: "Replace photo" })).toBeInTheDocument();
  expect(screen.getByRole("img", { name: "Bella" })).toHaveAttribute("src", "https://store/new");
  expect(api.get.mock.calls.filter(([url]) => url === "/horses/h-1")).toHaveLength(2);
});

test("a save that finishes after another horse was opened leaves that horse's page as it is", async () => {
  serve({
    "h-1": () => horse("h-1", "Bella", { photo_url: null, photo: BLOCK }),
    "h-2": () => horse("h-2", "Dancer", { photo_url: null, photo: BLOCK }),
  });
  let finishConfirm;
  api.post.mockImplementation((url) => (url.endsWith("/upload-intent")
    ? Promise.resolve({ data: { media_id: "m-1", uploads: { display: {}, thumb: {} } } })
    : new Promise((resolve) => { finishConfirm = () => resolve({ data: { photo: {} } }); })));
  mount();
  await screen.findByRole("button", { name: "Add photo" });
  fireEvent.change(screen.getByTestId("horse-photo-file"), { target: { files: [new File(["x"], "a.jpg")] } });
  fireEvent.click(await screen.findByRole("checkbox", { name: STATEMENT.text }));
  fireEvent.click(screen.getByRole("button", { name: "Save photo" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h-1/photo/m-1/confirm"));

  fireEvent.click(screen.getByRole("link", { name: "Open Dancer" }));
  expect(await screen.findByRole("img", { name: "No photo of Dancer" })).toBeInTheDocument();
  await act(async () => { finishConfirm(); });
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  expect(screen.getByRole("img", { name: "No photo of Dancer" })).toBeInTheDocument();
  expect(screen.queryByText("Bella")).not.toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
