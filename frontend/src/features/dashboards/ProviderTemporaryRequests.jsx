import React, { useEffect, useState } from "react";
import { Card } from "../../components/Primitives";
import ReadProblem from "../../components/ReadProblem";
import SignInAgain from "../../components/SignInAgain";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import { api } from "../../lib/api";
import { readFailure } from "../../lib/readFailure";

const heading = "Approved temporary requests";
const phases = { upcoming: "Upcoming", in_effect: "In effect", ended: "Ended" };

export default function ProviderTemporaryRequests() {
  const [result, setResult] = useState({ state: "loading" });
  const [refreshCount, setRefreshCount] = useState(0);
  const { capture, requestConfig, locked } = useOperationalContext();
  const refresh = () => {
    setResult({ state: "loading" });
    setRefreshCount(count => count + 1);
  };

  useEffect(() => {
    const current = capture();
    if (!current()) return;
    let pending = true;
    async function read() {
      try {
        const { data } = await api.get("/service-provider/temporary-requests", requestConfig);
        if (!pending || !current()) return;
        if (!Array.isArray(data?.items)) {
          setResult({ state: "failed" });
          return;
        }
        setResult({ state: "ready", rows: data.items });
      } catch (error) {
        if (!pending || !current()) return;
        // This read names no horse, so a 404 has one meaning: the feature is off, and then nothing shows.
        setResult({ state: error?.response?.status === 404 ? "off" : readFailure(error) });
      }
    }
    read();
    return () => { pending = false; };
  }, [capture, requestConfig, refreshCount]);

  if (locked || result.state === "off") return null;
  return (
    <section aria-labelledby="provider-temporary-requests-title" className="mb-8">
      <Card hover={false}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="provider-temporary-requests-title" className="text-lg font-semibold">{heading}</h2>
          {result.state === "ready" && (
            <button type="button" className="btn-secondary" onClick={refresh}>Refresh Requests</button>
          )}
        </div>
        {result.state === "loading" && <p role="status">Loading requests…</p>}
        {result.state === "signedOut" && <SignInAgain testid="provider-temporary-requests" />}
        {(result.state === "failed" || result.state === "refused") && (
          <ReadProblem kind={result.state} what="Temporary requests" testid="provider-temporary-requests" onRetry={refresh} />
        )}
        {result.state === "ready" && (result.rows.length === 0
          ? <p>No approved temporary requests.</p>
          : <ul className="divide-y divide-equine-hairline">
              {result.rows.map(row => (
                <li key={row.id} className="grid gap-1 py-3">
                  <h3 className="font-semibold">{row.horse_name}</h3>
                  <p>{row.requested}</p>
                  {row.approved_arrangement && <p><strong>Approved arrangement</strong> <span>{row.approved_arrangement}</span></p>}
                  {row.approved_dates && (
                    <p><strong>Approved dates</strong>{" "}
                      <time dateTime={row.approved_dates.start_date}>{row.approved_dates.start_date}</time>
                      {" to "}
                      <time dateTime={row.approved_dates.end_date}>{row.approved_dates.end_date}</time>
                    </p>
                  )}
                  {phases[row.phase] && <p>{phases[row.phase]}</p>}
                  {row.instructions && <p><strong>Instructions</strong> {row.instructions}</p>}
                  {row.note && <p>{row.note}</p>}
                </li>
              ))}
            </ul>)}
      </Card>
    </section>
  );
}
