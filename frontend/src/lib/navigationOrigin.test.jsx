import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import BackLink from "../components/BackLink";
import { PageHeader } from "../components/Primitives";
import { NavigationOriginTracker, originIdentity, resetNavigationOrigins, returnTargetFor, safeReturnTarget } from "./navigationOrigin";

function Where() { const l = useLocation(); return <output data-testid="where">{l.pathname}{l.search}</output>; }
function Go() {
  const navigate = useNavigate();
  return <>
    <button onClick={() => navigate(-1)}>browser back</button>
    <button onClick={() => navigate(1)}>browser forward</button>
    <button onClick={() => navigate("/arena-schedule?day=2", { replace: true })}>replace</button>
    <button onClick={() => navigate("/arena-schedule?day=3")}>push query</button>
  </>;
}
function Page({ children }) { return <div><BackLink />{children}</div>; }

function App({ initial = ["/owner-portal"], identity = "user-1:manager" }) {
  return (
    <MemoryRouter initialEntries={initial}>
      <NavigationOriginTracker identity={identity} />
      <Routes>
        <Route path="/owner-portal" element={<Page><Link to="/arena-schedule">Arena availability</Link></Page>} />
        <Route path="/lessons" element={<Page><Link to="/arena-schedule">Lesson location</Link></Page>} />
        <Route path="/arena-schedule" element={<PageHeader title="Arena Schedule" />} />
        <Route path="/maintenance" element={<Page>Maintenance home</Page>} />
        <Route path="/maintenance/issues/:id" element={<Page />} />
        <Route path="/terms" element={<Page><Link to="/arena-schedule">Arena</Link></Page>} />
      </Routes>
      <Where /><Go />
    </MemoryRouter>
  );
}

beforeEach(() => resetNavigationOrigins());

test("Back returns to the page the user came from, through browser back and forward", () => {
  render(<App />);
  fireEvent.click(screen.getByText("Arena availability"));
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/owner-portal");
  expect(screen.getByTestId("app-back")).toHaveAttribute("data-origin", "page");
  fireEvent.click(screen.getByText("browser back"));
  fireEvent.click(screen.getByText("browser forward"));
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/owner-portal");
  fireEvent.click(screen.getByTestId("app-back"));
  expect(screen.getByTestId("where")).toHaveTextContent("/owner-portal");
});

test("each origin stays with its own history entry", () => {
  render(<App initial={["/lessons"]} />);
  fireEvent.click(screen.getByText("Lesson location"));
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/lessons");
});

test("a replaced location keeps the page it was opened from", () => {
  render(<App />);
  fireEvent.click(screen.getByText("Arena availability"));
  fireEvent.click(screen.getByText("replace"));
  expect(screen.getByTestId("where")).toHaveTextContent("/arena-schedule?day=2");
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/owner-portal");
});

test("a page opened directly falls back to its feature's home", () => {
  render(<App initial={["/maintenance/issues/fmi_1"]} />);
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/maintenance");
  expect(screen.getByTestId("app-back")).toHaveAttribute("data-origin", "home");
});

test("a feature home opened directly shows no Back", () => {
  render(<App initial={["/arena-schedule"]} />);
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});

test("Back never leads to a page outside the signed-in app", () => {
  render(<App initial={["/terms"]} />);
  fireEvent.click(screen.getByText("Arena"));
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});

test("an origin from another signed-in user or role is forgotten", () => {
  const { rerender } = render(<App />);
  fireEvent.click(screen.getByText("Arena availability"));
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/owner-portal");
  act(() => rerender(<App identity={null} />));
  act(() => rerender(<App identity="user-2:owner" />));
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});

test("the session re-read on browser back/forward (identity unknown for a moment) keeps the origins", () => {
  const { rerender } = render(<App />);
  fireEvent.click(screen.getByText("Arena availability"));
  act(() => rerender(<App identity={undefined} />));
  act(() => rerender(<App identity="user-1:manager" />));
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/owner-portal");
});

test("signing out forgets the origins, even when the same person signs back in", () => {
  const { rerender } = render(<App />);
  fireEvent.click(screen.getByText("Arena availability"));
  act(() => rerender(<App identity={null} />));
  act(() => rerender(<App identity="user-1:manager" />));
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});

test("the identity is unknown while the session is read, and names the user, role and barn", () => {
  const user = { id: "u1", role: "barn_owner", barn_id: "barn-x" };
  expect(originIdentity({ user, loading: true })).toBeUndefined();
  expect(originIdentity({ user: null, loading: false })).toBeNull();
  expect(originIdentity({ user, loading: false })).toBe("u1:barn_owner:barn-x");
  expect(originIdentity({ user, loading: false, barnId: "barn-y" })).toBe("u1:barn_owner:barn-y");
  // No barn on the record is the primary barn, so reading it with and without one isn't a change of user.
  const legacy = { id: "u1", role: "barn_owner" };
  expect(originIdentity({ user: legacy, loading: false })).toBe(originIdentity({ user: { ...legacy, barn_id: "primary" }, loading: false }));
});

test("Back to the page opened from goes back through history, adding no entry", () => {
  render(<App />);
  fireEvent.click(screen.getByText("Arena availability"));
  fireEvent.click(screen.getByTestId("app-back"));
  expect(screen.getByTestId("where")).toHaveTextContent("/owner-portal");
  // The home offers no way "back" to the page just left; forward still holds it.
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("browser forward"));
  expect(screen.getByTestId("where")).toHaveTextContent("/arena-schedule");
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/owner-portal");
});

test("Back to a feature home records no origin there", () => {
  render(<App initial={["/maintenance/issues/fmi_1"]} />);
  fireEvent.click(screen.getByTestId("app-back"));
  expect(screen.getByTestId("where")).toHaveTextContent("/maintenance");
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});

test("a new query on the same page keeps where the page came from", () => {
  render(<App />);
  fireEvent.click(screen.getByText("Arena availability"));
  fireEvent.click(screen.getByText("push query"));
  expect(screen.getByTestId("where")).toHaveTextContent("/arena-schedule?day=3");
  expect(screen.getByTestId("app-back")).toHaveAttribute("href", "/owner-portal");
  fireEvent.click(screen.getByTestId("app-back"));
  expect(screen.getByTestId("where")).toHaveTextContent("/owner-portal");
});

test("only a local feature page other than this one is a return target", () => {
  const here = "/arena-schedule";
  expect(safeReturnTarget("/owner-portal?tab=availability#arena", here)).toBe("/owner-portal?tab=availability#arena");
  for (const unsafe of ["https://example.com/owner-portal", "//example.com/owner-portal", "/\\example.com", "/%2F%2Fexample.com",
                        "/login", "/api/horses", "/admin/portal/dashboard", "/terms", "/unknown/page", "/arena-schedule?day=3", null, 42]) {
    expect(safeReturnTarget(unsafe, here)).toBeNull();
  }
});

test("an explicit origin in the link state wins over the recorded one, once checked", () => {
  expect(returnTargetFor({ pathname: "/maintenance/issues/fmi_1", state: { from: "/equipment" }, key: "k" }))
    .toEqual({ to: "/equipment", origin: true, steps: null });
  expect(returnTargetFor({ pathname: "/maintenance/issues/fmi_1", state: { from: "https://example.com" }, key: "k" }))
    .toEqual({ to: "/maintenance", origin: false, steps: null });
});

test("outside a router the page header renders without a Back", () => {
  render(<PageHeader title="Public title" />);
  expect(screen.getByText("Public title")).toBeInTheDocument();
  expect(screen.queryByTestId("app-back")).not.toBeInTheDocument();
});
