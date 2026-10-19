import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import OwnerWellbeingPanel from "./OwnerWellbeingPanel";
const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
const open = profile => render(<MemoryRouter><OwnerWellbeingPanel profile={profile}/><Location/></MemoryRouter>);

test.each([
  ['owner','Open my horses','/my-horses','Open care records','/my-horses/care'],
  ['guardian','View rider lessons','/my-lessons','View shared documents','/owner-documents'],
  ['rider','View my lessons','/my-lessons','View shared documents','/owner-documents'],
])('%s keeps useful links and answers record, follow-up, visibility and first-week questions', (profile,first,to,second,secondTo) => {
  open(profile);
  expect(screen.getByRole('link',{name:new RegExp(`^${first} `)})).toHaveAttribute('href',to);
  expect(screen.getByRole('link',{name:new RegExp(`^${second} `)})).toHaveAttribute('href',secondTo);
  for (const heading of ['Current records','Questions and follow-up','Access and sharing','Getting started']) {
    const title=screen.getByRole('heading',{name:heading});
    expect(title.closest('section').textContent.length).toBeGreaterThan(80);
  }
  expect(screen.getByTestId('personal-guidance-care_status')).toHaveTextContent(/check.*dates.*status/i);
  expect(screen.getByTestId('personal-guidance-request_path')).toHaveTextContent(profile === 'owner' ? 'recorded replies and request status' : 'conversations already shared with you');
  expect(screen.getByTestId('personal-guidance-visibility_boundary')).toHaveTextContent(/current.*access/i);
  expect(screen.getByTestId('personal-guidance-first_week')).toHaveTextContent(/profile menu/);
  expect(screen.queryByText(/North Star|provider-required|connect daily digest|Add governed|gated-read-only|Wellbeing Trust Map/i)).not.toBeInTheDocument();
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('link',{name:new RegExp(`^${first} `)}));
  expect(screen.getByTestId('location')).toHaveTextContent(to);
});

test('owner guidance never treats absent data or this home as completed care',()=>{
  open('owner');
  expect(screen.getByTestId('personal-guidance-visibility_boundary')).toHaveTextContent('missing or empty record is not proof that care is complete');
  expect(screen.getByTestId('personal-guidance-request_path')).toHaveTextContent('decision that needs your response');
  expect(screen.getByTestId('personal-guidance-request_path')).not.toHaveTextContent(/mark care complete|safe to ignore|all clear/i);
  expect(screen.getByTestId('personal-guidance-first_week')).toHaveTextContent('linked horse');
  expect(screen.getByTestId('personal-guidance-first_week')).toHaveTextContent('Ask the barn about missing links or records');
});

test.each(['guardian','rider'])('%s guidance does not create direct-minor authority or implied signed consent',profile=>{
  open(profile);
  expect(screen.getByTestId('personal-guidance-request_path')).toHaveTextContent('conversations already shared with you');
  expect(screen.getByTestId('personal-guidance-request_path')).toHaveTextContent('reply only when the conversation offers that action');
  expect(screen.getByTestId('personal-guidance-visibility_boundary')).toHaveTextContent('does not replace guardian consent or signed documents');
  for(const link of screen.getAllByRole('link')) expect(['/my-lessons','/owner-documents']).toContain(link.getAttribute('href'));
  expect(within(screen.getByTestId('personal-guidance-request_path')).queryByRole('button')).not.toBeInTheDocument();
});
