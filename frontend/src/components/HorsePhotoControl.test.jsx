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

const mount = (horse, onChanged = jest.fn(async () => {}), prepare = jest.fn(async () => ({ display: DISPLAY, thumb: THUMB }))) => {
  render(<HorsePhotoControl horse={horse} onChanged={onChanged} prepare={prepare} />);
  return { onChanged, prepare };
};
const choose = () => fireEvent.change(screen.getByTestId("horse-photo-file"), { target: { files: [new File(["x"], "a.jpg")] } });
const refusal = (detail, status = 409) => Object.assign(new Error(String(status)), { response: { status, data: { detail } } });

beforeEach(() => {
  api.post.mockReset();
  api.delete.mockReset();
  putToIntent.mockReset();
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
});

test("no photo shows the horse's initial, named for screen readers", () => {
  mount({ ...HORSE, photo_url: null, photo: block({ can_edit: false }) });
  expect(screen.getByRole("img", { name: "No photo of Bella" })).toHaveTextContent("B");
});

test("the statement is shown and must be confirmed before a photo can be chosen", () => {
  mount({ ...HORSE, photo_url: null, photo: block() });
  fireEvent.click(screen.getByTestId("horse-photo-add"));
  expect(screen.getByText(STATEMENT.text)).toBeInTheDocument();
  expect(screen.getByTestId("horse-photo-choose")).toBeDisabled();
  fireEvent.click(screen.getByTestId("horse-photo-statement"));
  expect(screen.getByTestId("horse-photo-choose")).toBeEnabled();
  fireEvent.click(screen.getByTestId("horse-photo-cancel"));
  expect(screen.getByTestId("horse-photo-add")).toHaveTextContent("Add photo");
  expect(screen.queryByText(STATEMENT.text)).not.toBeInTheDocument();
});

test("saving asks for links with both copies and the statement, sends each copy, confirms, then reads the horse again", async () => {
  api.post.mockImplementation(async (url) => (url.endsWith("/upload-intent") ? { data: INTENT } : { data: { photo: {} } }));
  const { onChanged, prepare } = mount({ ...HORSE, photo_url: null, photo: block() });
  fireEvent.click(screen.getByTestId("horse-photo-add"));
  fireEvent.click(screen.getByTestId("horse-photo-statement"));
  choose();
  await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
  expect(prepare).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenNthCalledWith(1, "/horses/h-1/photo/upload-intent", {
    display: { mime_type: "image/jpeg", byte_size: 1234, width: 1600, height: 1200 },
    thumb: { mime_type: "image/jpeg", byte_size: 321, width: 640, height: 480 },
    statement_key: "no_person_v1",
  });
  expect(putToIntent).toHaveBeenNthCalledWith(1, INTENT.uploads.display, DISPLAY.blob);
  expect(putToIntent).toHaveBeenNthCalledWith(2, INTENT.uploads.thumb, THUMB.blob);
  expect(api.post).toHaveBeenNthCalledWith(2, "/horses/h-1/photo/m-1/confirm");
  expect(screen.getByTestId("horse-photo-add")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-photo-error")).not.toBeInTheDocument();
});

test("a refusal shows the server's own words, whether a sentence or a coded message", async () => {
  api.post.mockRejectedValueOnce(refusal("This profile was merged into another horse. Edit that horse instead."));
  const { onChanged } = mount({ ...HORSE, photo_url: null, photo: block() });
  fireEvent.click(screen.getByTestId("horse-photo-add"));
  fireEvent.click(screen.getByTestId("horse-photo-statement"));
  choose();
  expect(await screen.findByRole("alert")).toHaveTextContent("This profile was merged into another horse. Edit that horse instead.");

  api.post.mockImplementation(async (url) => {
    if (url.endsWith("/upload-intent")) return { data: INTENT };
    throw refusal({ code: "not_a_photo", message: "This file is not a JPEG photo this app can show. Choose the photo again." }, 400);
  });
  choose();
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("This file is not a JPEG photo this app can show."));
  expect(onChanged).not.toHaveBeenCalled();
});

test("a picture that cannot be prepared says why and sends nothing", async () => {
  const prepare = jest.fn(async () => { throw Object.assign(new Error("x"), { photoProblem: "This photo's file is too large to save. Choose another photo." }); });
  mount({ ...HORSE, photo_url: null, photo: block() }, jest.fn(), prepare);
  fireEvent.click(screen.getByTestId("horse-photo-add"));
  fireEvent.click(screen.getByTestId("horse-photo-statement"));
  choose();
  expect(await screen.findByRole("alert")).toHaveTextContent("This photo's file is too large to save. Choose another photo.");
  expect(api.post).not.toHaveBeenCalled();
  expect(putToIntent).not.toHaveBeenCalled();
});

test("a photo already there offers Change and Remove; Remove asks first, then removes and reads again", async () => {
  api.delete.mockResolvedValue({ data: { removed: true } });
  const { onChanged } = mount({ ...HORSE, photo_url: "https://store/display", photo: block({ source: "uploaded", kind: "image" }) });
  expect(screen.getByTestId("horse-photo-add")).toHaveTextContent("Change photo");
  fireEvent.click(screen.getByTestId("horse-photo-remove"));
  expect(screen.getByText("Remove this photo from Bella's profile?")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("horse-photo-remove-cancel"));
  expect(api.delete).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("horse-photo-remove"));
  fireEvent.click(screen.getByTestId("horse-photo-remove-confirm"));
  await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
  expect(api.delete).toHaveBeenCalledWith("/horses/h-1/photo");
});

test("a typed address counts as a photo to change or remove", () => {
  mount({ ...HORSE, photo_url: "https://typed/a.jpg", photo: block({ source: "typed", kind: "image" }) });
  expect(screen.getByTestId("horse-photo")).toHaveAttribute("src", "https://typed/a.jpg");
  expect(screen.getByTestId("horse-photo-add")).toHaveTextContent("Change photo");
  expect(screen.getByTestId("horse-photo-remove")).toBeInTheDocument();
});

test("a failed remove says so and keeps the photo", async () => {
  api.delete.mockRejectedValue(new Error("Network Error"));
  const { onChanged } = mount({ ...HORSE, photo_url: "https://store/display", photo: block({ source: "uploaded", kind: "image" }) });
  fireEvent.click(screen.getByTestId("horse-photo-remove"));
  fireEvent.click(screen.getByTestId("horse-photo-remove-confirm"));
  expect(await screen.findByRole("alert")).toHaveTextContent("The photo could not be removed. Try again.");
  expect(onChanged).not.toHaveBeenCalled();
});
