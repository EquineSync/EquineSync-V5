// The Press page: the approved press sheet's words for journalists, show
// organizers and partners, the About paragraph to copy, the logo files to
// download, and the press address. Its words live in lib/pressContent.js;
// this file is layout only.
import React, { useState } from "react";
import { Check, Copy, Download, Mail } from "lucide-react";
import { PRESS } from "../lib/pressContent";
import { BUTTON_OUTLINE, BUTTON_PRIMARY } from "../lib/siteButtons";
import { MarketingShell, PageIntro } from "./Landing";

const H2 = ({ children }) => <h2 className="es-hero text-3xl md:text-4xl text-equine-charcoal">{children}</h2>;

function CopyAbout() {
  const [result, setResult] = useState(null); // "copied" or "failed"
  const copied = result === "copied";
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(PRESS.about.text);
      setResult("copied");
    } catch {
      setResult("failed");
    }
  };
  if (!navigator.clipboard) return null;
  return (
    <>
      <button type="button" onClick={copy} className={`${BUTTON_OUTLINE} mt-6 px-5 py-2.5 text-base`} data-testid="press-copy-about">
        {copied ? <Check className="w-4 h-4" aria-hidden="true" /> : <Copy className="w-4 h-4" aria-hidden="true" />}
        {copied ? "Copied" : "Copy Text"}
      </button>
      {result === "failed" && <p role="alert" className="mt-3 text-[15px]">Couldn't copy. Select the text above instead.</p>}
    </>
  );
}

function LogoCard({ file }) {
  const dark = file.ground === "dark";
  return (
    <li className="rounded-2xl border border-equine-field bg-white overflow-hidden" data-testid="press-logo">
      <div className={`h-40 flex items-center justify-center p-6 ${dark ? "bg-equine-charcoal" : "bg-equine-frost"}`}>
        <img src={file.svg} alt={file.name} className="max-h-full max-w-full" loading="lazy" />
      </div>
      <div className="p-5">
        <h3 className="text-base font-semibold text-equine-charcoal">{file.name}</h3>
        <div className="mt-3 flex flex-wrap gap-3">
          {[["SVG", file.svg], ["PNG", file.png]].map(([kind, href]) => (
            <a key={kind} href={href} download className={`${BUTTON_OUTLINE} px-4 py-2 text-[15px]`} aria-label={`Download ${file.name} as ${kind}`}>
              <Download className="w-4 h-4" aria-hidden="true" /> {kind}
            </a>
          ))}
        </div>
      </div>
    </li>
  );
}

export default function PressPage() {
  return (
    <MarketingShell title="Press" testId="press-page">
      <PageIntro eyebrow={PRESS.eyebrow} title={PRESS.headline}>{PRESS.oneLine}</PageIntro>
      <section className="bg-equine-frost text-equine-charcoal">
        <div className="max-w-7xl mx-auto px-6 md:px-12 pb-16 grid grid-cols-1 lg:grid-cols-12 gap-10 lg:gap-16">
          <div className="lg:col-span-7">
            <H2>{PRESS.whatItIs.title}</H2>
            <p className="mt-5 text-[18px] leading-[1.7] max-w-[62ch]">{PRESS.whatItIs.text}</p>
            <div className="mt-12"><H2>{PRESS.apart.title}</H2></div>
            <ul className="mt-5 space-y-4 max-w-[62ch]">
              {PRESS.apart.points.map(([lead, rest]) => (
                <li key={lead} className="text-[18px] leading-[1.6]">
                  <span className="font-semibold">{lead}</span> {rest}
                </li>
              ))}
            </ul>
            <div className="mt-12"><H2>{PRESS.whoItIsFor.title}</H2></div>
            <p className="mt-5 text-[18px] leading-[1.7] max-w-[62ch]">{PRESS.whoItIsFor.text}</p>
          </div>
          <aside className="lg:col-span-5 space-y-8">
            <div className="rounded-2xl bg-equine-lilacMist p-7" data-testid="press-about">
              <h2 className="text-xl font-semibold">{PRESS.about.title}</h2>
              <p className="mt-4 text-[17px] leading-[1.7]">{PRESS.about.text}</p>
              <CopyAbout />
            </div>
            <div className="rounded-2xl border border-equine-field bg-white p-7" data-testid="press-facts">
              <h2 className="text-xl font-semibold">{PRESS.facts.title}</h2>
              <p className="mt-4 text-[17px] leading-[1.7]">{PRESS.facts.text}</p>
            </div>
            <div className="rounded-2xl border border-equine-field bg-white p-7" data-testid="press-contact">
              <h2 className="text-xl font-semibold">{PRESS.contact.title}</h2>
              <a href={`mailto:${PRESS.contact.email}`} className={`${BUTTON_PRIMARY} mt-5 px-6 py-3 text-base`}>
                <Mail className="w-4 h-4" aria-hidden="true" /> {PRESS.contact.email}
              </a>
            </div>
          </aside>
        </div>
      </section>
      <section className="bg-equine-frost text-equine-charcoal border-t border-equine-field">
        <div className="max-w-7xl mx-auto px-6 md:px-12 py-16">
          <H2>{PRESS.logos.title}</H2>
          <ul className="mt-8 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-6" data-testid="press-logos">
            {PRESS.logos.files.map((file) => <LogoCard key={file.svg} file={file} />)}
          </ul>
        </div>
      </section>
    </MarketingShell>
  );
}
