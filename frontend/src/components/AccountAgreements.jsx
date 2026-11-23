import React from "react";
import { LEGAL_DOCS } from "../lib/legalVersions";

export function presentedAgreements(values) {
  return { accept_terms: values.accept_terms, accept_privacy: values.accept_privacy,
    terms_version: LEGAL_DOCS.terms.version, privacy_version: LEGAL_DOCS.privacy.version };
}

export const uncheckedAgreements = { accept_terms: false, accept_privacy: false };

export default function AccountAgreements({ values, onChange, prefix, forRider }) {
  return (
    <div className="space-y-3" data-testid={prefix + "-consent"}>
      {["terms", "privacy"].map((key) => {
        const doc = LEGAL_DOCS[key];
        const field = "accept_" + key;
        return (
          <label key={key} className="flex items-start gap-3 text-sm">
            <input type="checkbox" required checked={values[field]} onChange={e => onChange(field, e.target.checked)}
              className="mt-1" data-testid={prefix + "-accept-" + key} />
            <span>I agree{forRider ? " for " + forRider : ""} to the EquineSync{" "}
              <a href={doc.path} target="_blank" rel="noopener noreferrer" className="underline"
                data-testid={prefix + "-" + key + "-link"}>{doc.title}</a>{" "}
              (version {doc.version}).
            </span>
          </label>
        );
      })}
    </div>
  );
}
