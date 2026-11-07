import React from "react";
import CertificateVetName, { asksVetName, isVetNameQuestion } from "../CertificateVetName";

const texts = (items) => Array.isArray(items) ? items.filter(item => typeof item === "string") : [];

export default function MigrationSourceReview({ job, previous = false, earlierVetName = "" }) {
  const result = job?.draft_result;
  if (!result || typeof result !== "object") return null;
  const observations = Array.isArray(result.care_evidence?.observations) ? result.care_evidence.observations : [];
  const boxed = !previous && asksVetName(job);   // its question sits with its box
  const questions = [...texts(result.review_questions).filter(text => !(boxed && isVetNameQuestion(text))), ...texts(result.missing_information)];
  return <section aria-label={previous ? "Previous migration response" : "Migration assistant response"} className="rounded border p-3 space-y-2">
    <h5 className="font-semibold">{previous ? "Previous private response" : "Review what the assistant found"}</h5>
    <p>This is planned care information from your supplied source. It does not select a horse, approve instructions, or record feeding or medication as completed.</p>
    {typeof result.review_summary === "string" && <p>{result.review_summary}</p>}
    <ul>{observations.filter(row => row && typeof row.text === "string").map((row, i) => <li key={i} className="my-2">
      <p>{row.text}</p>{typeof row.horse_text === "string" && <p>Name written in source (not matched): {row.horse_text}</p>}
      <ul>{texts(row.uncertainties).map((text, j) => <li key={j}>Needs clarification: {text}</li>)}</ul>
    </li>)}</ul>
    {questions.length > 0 && <div><h6 className="font-semibold">Questions to resolve</h6><ul>{questions.map((text, i) => <li key={i}>{text}</li>)}</ul></div>}
    {(!previous || job.certificate_answer) && <CertificateVetName key={job.id} job={job} earlierName={earlierVetName} readOnly={previous} />}
    {!observations.length && <p>No readable care candidates were returned. Keep the source for manual review; no care information was applied.</p>}
  </section>;
}
