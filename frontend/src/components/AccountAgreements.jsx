import React from "react";
import { LEGAL_DOCS } from "../lib/legalVersions";

export const uncheckedAgreements = { accept_terms: false, accept_privacy: false };

export default function AccountAgreements({ values, onChange, prefix }) {
  return (
    <div className="space-y-3" data-testid={prefix + "-consent"}>
      {["terms", "privacy"].map((key) => {
        const doc = LEGAL_DOCS[key];
        const field = "accept_" + key;
        return (
          <label key={key} className="flex items-start gap-3 text-sm">
            <input type="checkbox" checked={values[field]} onChange={e => onChange(field, e.target.checked)}
              className="mt-1" data-testid={prefix + "-accept-" + key} />
            <span>I agree to the EquineSync{" "}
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
