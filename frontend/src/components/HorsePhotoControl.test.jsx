import fs from "fs";
import path from "path";
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import HorsePhotoControl from "./HorsePhotoControl";
import { api } from "../lib/api";
import { putToIntent } from "../lib/uploads";

// FU-HLC-01 slice 1: the profile card's photo and its control. The server's photo block decides what is shown.
jest.mock("../lib/api", () => ({ api: { post: jest.fn(), delete: jest.fn() } }));
jest.mock("../lib/uploads", () => ({ putToIntent: jest.fn() }));

const STATEMENT = { key: "no_person_v1", text: "No person can be recognised in this photo." };
const block = (over = {}) => ({ source: "none", kind: null, media_id: null, width: null, height: null, uploaded_at: null,
  can_edit: true, statement: STATEMENT, ...over });
const HORSE = { id: "h-1", name: "Bella" };
const DISPLAY = { blob: { size: 1234 }, width: 1600, height: 1200 };
const THUMB = { blob: { size: 321 }, width: 640, height: 480 };
const INTENT = { media_id: "m-1", uploads: { display: { upload_url: "https://store/d" }, thumb: { upload_url: "https://store/t" } } };
const COPIES = { display: DISPLAY, thumb: THUMB };

const mount = (horse, onChanged = jest.fn(async () => {}), prepare = jest.fn(async () => COPIES)) => {
  render(<HorsePhotoControl horse={horse} onChanged={onChanged} prepare={prepare} />);
  return { onChanged, prepare };
};
const choose = () => fireEvent.change(screen.getByTestId("horse-photo-file"), { target: { files: [new File(["x"], "a.jpg")] } });
const chosen = async () => { choose(); await screen.findByTestId("horse-photo-preview"); };
// The rule for new UI: no platinum, inkSoft, amber or graphite text, nor the dark-page colours, on this light card.
const EXCLUDED = /text-equine-(platinum|inkSoft|amber|graphite|lavenderDeep|ivory)|equine-cloud/;
const refusal = (detail, status = 409) => Object.assign(new Error(String(status)), { response: { status, data: { detail } } });

beforeEach(() => {
  api.post.mockReset();
  api.delete.mockReset();
  putToIntent.mockReset();
  URL.createObjectURL = jest.fn(() => "blob:preview");
  URL.revokeObjectURL = jest.fn();
});

test("with the switch off (no photo block) the card is drawn as before, with no control", () => {
  // The profile card's markup before FU-HLC-01, rendered the same way.
  const before = render(<div className="aspect-[4/3]"><img src="https://typed/a.jpg" alt="Bella" className="w-full h-full object-cover" /></div>);
  const now = render(<HorsePhotoControl horse={{ ...HORSE, photo_url: "https://typed/a.jpg" }} onChanged={jest.fn()} />);
  expect(now.container.innerHTML).toBe(before.container.innerHTML);
  expect(now.container.querySelector("img").getAttribute("src")).toBe("https://typed/a.jpg");
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("someone who may not edit sees the photo and no control", () => {
  mount({ ...HORSE, photo_url: "https://store/display", photo: block({ source: "uploaded", can_edit: false }) });
  expect(screen.getByTestId("horse-photo")).toHaveAttribute("src", "https://store/display");
  expect(screen.queryByTestId("horse-photo-control")).not.toBeInTheDocument();
  expect(screen.queryByTestId("horse-photo-file")).not.toBeInTheDocument();
});

test("no photo shows the horse's initial, named for screen readers", () => {
  mount({ ...HORSE, photo_url: null, photo: block({ can_edit: false }) });
  expect(screen.getByRole("img", { name: "No photo of Bella" })).toHaveTextContent("B");
});

test("Add photo opens the file picker; the drawn copy is shown with the statement, which must be confirmed to save", async () => {
  const { prepare } = mount({ ...HORSE, photo_url: null, photo: block() });
  const click = jest.spyOn(screen.getByTestId("horse-photo-file"), "click");
  fireEvent.click(screen.getByRole("button", { name: "Add photo" }));
  expect(click).toHaveBeenCalledTimes(1);
  await chosen();
  expect(prepare).toHaveBeenCalledTimes(1);
  expect(URL.createObjectURL).toHaveBeenCalledWith(DISPLAY.blob);
  expect(screen.getByRole("img", { name: "New photo of Bella, not saved yet" })).toHaveAttribute("src", "blob:preview");
  expect(screen.getByTestId("horse-photo-control")).toContainElement(screen.getByTestId("horse-photo-preview"));
  expect(screen.getByRole("img", { name: "No photo of Bella" })).toBeInTheDocument();
  expect(screen.getByText(STATEMENT.text)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save photo" })).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: STATEMENT.text }));
  expect(screen.getByRole("button", { name: "Save photo" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("button", { name: "Add photo" })).toBeInTheDocument();
  expect(screen.queryByText(STATEMENT.text)).not.toBeInTheDocument();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:preview");
  expect(api.post).not.toHaveBeenCalled();
});

test("saving asks for links with both copies and the statement, sends each copy, confirms, then reads the horse again", async () => {
  const order = [];
  api.post.mockImplementation(async (url) => { order.push(url); return url.endsWith("/upload-intent") ? { data: INTENT } : { data: { photo: {} } }; });
  putToIntent.mockImplementation(async (target) => { order.push(target.upload_url); });
  const onChanged = jest.fn(async () => { order.push("re-read"); });
  mount({ ...HORSE, photo_url: null, photo: block() }, onChanged);
  await chosen();
  fireEvent.click(screen.getByRole("checkbox", { name: STATEMENT.text }));
  fireEvent.click(screen.getByRole("button", { name: "Save photo" }));
  await waitFor(() => expect(onChanged).toHaveBeenCalledWith("h-1"));
  expect(order).toEqual(["/horses/h-1/photo/upload-intent", "https://store/d", "https://store/t", "/horses/h-1/photo/m-1/confirm", "re-read"]);
  expect(api.post).toHaveBeenNthCalledWith(1, "/horses/h-1/photo/upload-intent", {
    display: { mime_type: "image/jpeg", byte_size: 1234, width: 1600, height: 1200 },
    thumb: { mime_type: "image/jpeg", byte_size: 321, width: 640, height: 480 },
    statement_key: "no_person_v1",
  });
  expect(putToIntent).toHaveBeenNthCalledWith(1, INTENT.uploads.display, DISPLAY.blob);
  expect(putToIntent).toHaveBeenNthCalledWith(2, INTENT.uploads.thumb, THUMB.blob);
  expect(screen.getByRole("button", { name: "Add photo" })).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("the thumbnail is sent only once the display copy has been", async () => {
  let sent;
  api.post.mockImplementation(async (url) => (url.endsWith("/upload-intent") ? { data: INTENT } : { data: { photo: {} } }));
  putToIntent.mockImplementationOnce(() => new Promise((resolve) => { sent = resolve; })).mockResolvedValueOnce(undefined);
  const { onChanged } = mount({ ...HORSE, photo_url: null, photo: block() });
  await chosen();
  fireEvent.click(screen.getByRole("checkbox", { name: STATEMENT.text }));
  fireEvent.click(screen.getByRole("button", { name: "Save photo" }));
  await waitFor(() => expect(putToIntent).toHaveBeenCalledTimes(1));
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(putToIntent).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledTimes(1);
  sent();
  await waitFor(() => expect(onChanged).toHaveBeenCalledWith("h-1"));
  expect(putToIntent).toHaveBeenCalledTimes(2);
});

test("an upload that fails is never confirmed, says so, keeps the earlier photo showing and the drawn copy to try again", async () => {
  api.post.mockResolvedValue({ data: INTENT });
  putToIntent.mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error("Network Error"));
  const { onChanged } = mount({ ...HORSE, photo_url: "https://store/old", photo: block({ source: "uploaded", kind: "image" }) });
  await chosen();
  expect(screen.getByRole("img", { name: "Bella" })).toHaveAttribute("src", "https://store/old");
  fireEvent.click(screen.getByRole("checkbox", { name: STATEMENT.text }));
  fireEvent.click(screen.getByRole("button", { name: "Save photo" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The photo could not be saved. Try again.");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(onChanged).not.toHaveBeenCalled();
  expect(screen.getByRole("img", { name: "Bella" })).toHaveAttribute("src", "https://store/old");
  expect(screen.getByRole("img", { name: "New photo of Bella, not saved yet" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save photo" })).toBeEnabled();
});

test.each([
  ["a sentence", refusal("This profile was merged into another horse. Edit that horse instead."),
    "This profile was merged into another horse. Edit that horse instead."],
  ["a coded message", refusal({ code: "not_a_photo", message: "This file is not a JPEG photo this app can show. Choose the photo again." }, 400),
    "This file is not a JPEG photo this app can show. Choose the photo again."],
  ["no answer", new Error("Network Error"), "The photo could not be saved. Try again."],
])("a confirm refusal with %s shows those words and reads nothing again", async (_, err, words) => {
  api.post.mockImplementation(async (url) => { if (url.endsWith("/upload-intent")) return { data: INTENT }; throw err; });
  const { onChanged } = mount({ ...HORSE, photo_url: "https://store/old", photo: block({ source: "uploaded", kind: "image" }) });
  await chosen();
  fireEvent.click(screen.getByRole("checkbox", { name: STATEMENT.text }));
  fireEvent.click(screen.getByRole("button", { name: "Save photo" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(words);
  expect(onChanged).not.toHaveBeenCalled();
  expect(screen.getByRole("img", { name: "Bella" })).toHaveAttribute("src", "https://store/old");
});

test("a picture the browser cannot open, with no reason of its own, gets the design's sentence", async () => {
  mount({ ...HORSE, photo_url: null, photo: block() }, jest.fn(), jest.fn(async () => { throw new Error("decode"); }));
  choose();
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "This browser cannot open this photo. Choose a JPEG or PNG, or save the photo as a JPEG first.");
});

test("Cancel after a failed save, or Keep after a failed remove, takes the failure's sentence away", async () => {
  api.post.mockRejectedValue(new Error("Network Error"));
  api.delete.mockRejectedValue(new Error("Network Error"));
  mount({ ...HORSE, photo_url: "https://store/old", photo: block({ source: "uploaded", kind: "image" }) });
  await chosen();
  fireEvent.click(screen.getByRole("checkbox", { name: STATEMENT.text }));
  fireEvent.click(screen.getByRole("button", { name: "Save photo" }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Remove photo" }));
  fireEvent.click(screen.getByRole("button", { name: "Remove photo" }));
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Keep the photo" }));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("a picture that cannot be prepared says why, shows no copy and sends nothing", async () => {
  const prepare = jest.fn(async () => { throw Object.assign(new Error("x"), { photoProblem: "This photo's file is too large to save. Choose another photo." }); });
  mount({ ...HORSE, photo_url: null, photo: block() }, jest.fn(), prepare);
  choose();
  expect(await screen.findByRole("alert")).toHaveTextContent("This photo's file is too large to save. Choose another photo.");
  expect(screen.queryByTestId("horse-photo-preview")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Save photo" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  expect(putToIntent).not.toHaveBeenCalled();
});

test("a photo already there offers Replace and Remove; Remove asks first, then removes and reads again", async () => {
  api.delete.mockResolvedValue({ data: { removed: true } });
  const { onChanged } = mount({ ...HORSE, photo_url: "https://store/display", photo: block({ source: "uploaded", kind: "image" }) });
  expect(screen.getByRole("button", { name: "Replace photo" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Remove photo" }));
  expect(screen.getByText("Remove this photo from Bella's profile?")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Keep the photo" }));
  expect(api.delete).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Remove photo" }));
  fireEvent.click(screen.getByRole("button", { name: "Remove photo" }));
  await waitFor(() => expect(onChanged).toHaveBeenCalledWith("h-1"));
  expect(api.delete).toHaveBeenCalledWith("/horses/h-1/photo");
});

test("a typed address counts as a photo to replace or remove", () => {
  mount({ ...HORSE, photo_url: "https://typed/a.jpg", photo: block({ source: "typed", kind: "image" }) });
  expect(screen.getByTestId("horse-photo")).toHaveAttribute("src", "https://typed/a.jpg");
  expect(screen.getByRole("button", { name: "Replace photo" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Remove photo" })).toBeInTheDocument();
});

test("a failed remove says so and keeps the photo", async () => {
  api.delete.mockRejectedValue(new Error("Network Error"));
  const { onChanged } = mount({ ...HORSE, photo_url: "https://store/display", photo: block({ source: "uploaded", kind: "image" }) });
  fireEvent.click(screen.getByRole("button", { name: "Remove photo" }));
  fireEvent.click(screen.getByRole("button", { name: "Remove photo" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The photo could not be removed. Try again.");
  expect(screen.getByTestId("horse-photo")).toHaveAttribute("src", "https://store/display");
  expect(onChanged).not.toHaveBeenCalled();
});

test("every button of the control is at least 44 px high and looks disabled when it is, and the control uses no colour the rule for new UI excludes", async () => {
  const sized = () => screen.getAllByRole("button").forEach((button) => {
    expect(button.className).toMatch(/(^|\s)min-h-\[44px\](\s|$)/);
    expect(button.className).toMatch(/(^|\s)disabled:opacity-50(\s|$)/);
  });
  const { container } = render(<HorsePhotoControl horse={{ ...HORSE, photo_url: "https://store/display", photo: block({ source: "uploaded", kind: "image" }) }}
    onChanged={jest.fn()} prepare={jest.fn(async () => COPIES)} />);
  sized();
  fireEvent.click(screen.getByRole("button", { name: "Remove photo" }));
  sized();
  fireEvent.click(screen.getByRole("button", { name: "Keep the photo" }));
  await chosen();
  sized();
  expect(container.innerHTML).not.toMatch(EXCLUDED);
});

test("no state of the control, drawn or not, uses a colour the rule for new UI excludes", () => {
  // Read from the source, so the busy line, the error line, the placeholder and the remove question are all covered.
  expect(fs.readFileSync(path.join(__dirname, "HorsePhotoControl.jsx"), "utf8")).not.toMatch(EXCLUDED);
});
