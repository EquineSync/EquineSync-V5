import { useEffect, useState } from "react";
import { api } from "./api";

// FF-46-R003/R004 (service openings) and FF-46-R005 (temporary requests): whether this environment has each one
// switched on. A horse's own temporary-request read answers 404 both when the feature is off and when there is no such
// horse, so it cannot say. Each is asked once per page load and shared, as lib/arrivalsCapability.js does. Only the
// server's own "available: true" shows anything; a read that fails shows nothing and is asked again next time.
function capability(path) {
  let pending = null;
  return {
    ask() {
      if (!pending) {
        const request = Promise.resolve()
          .then(() => api.get(path))
          .then((response) => response?.data?.available === true)
          .catch(() => {
            if (pending === request) pending = null;
            return false;
          });
        pending = request;
      }
      return pending;
    },
    forget() { pending = null; },
  };
}

const serviceOpenings = capability("/service-openings/capabilities");
const temporaryRequests = capability("/temporary-requests/capabilities");

export function resetServiceRequestCapabilities() {
  serviceOpenings.forget();
  temporaryRequests.forget();
}

function useCapability(feature, enabled) {
  const [available, setAvailable] = useState(false);
  useEffect(() => {
    if (!enabled) {
      setAvailable(false);
      return undefined;
    }
    let live = true;
    feature.ask().then((value) => { if (live) setAvailable(value); });
    return () => { live = false; };
  }, [feature, enabled]);
  return available;
}

export const useServiceOpeningsAvailable = (enabled = true) => useCapability(serviceOpenings, enabled);
export const useTemporaryRequestsAvailable = (enabled = true) => useCapability(temporaryRequests, enabled);
