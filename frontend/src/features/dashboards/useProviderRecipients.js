import { useCallback, useRef, useState } from "react";
import { api } from "../../lib/api";

// The people a provider may name for a granted horse (GET /service-provider/messages/recipients): the owner, the
// trainer, the barn's admin and managers, never a minor. That route is gated by the plan's messaging capability and
// records a refusal, so it is read only where `granted` is true, once per horse, when a horse is chosen.
// Each horse's state: undefined (not read), "loading", "failed", or the list of { user_id, name, role, relation }.
export default function useProviderRecipients(granted, capture, requestConfig) {
  const [byHorse, setByHorse] = useState({});
  const asked = useRef({});
  const read = useCallback(async (horseId, again = false) => {
    if (!granted || !horseId || (asked.current[horseId] && !again)) return;
    asked.current[horseId] = true;
    const current = capture();
    setByHorse((now) => ({ ...now, [horseId]: "loading" }));
    try {
      const { data } = await api.get("/service-provider/messages/recipients",
        { ...requestConfig, params: { horse_id: horseId } });
      if (current()) setByHorse((now) => ({ ...now, [horseId]: Array.isArray(data?.recipients) ? data.recipients : "failed" }));
    } catch {
      if (current()) setByHorse((now) => ({ ...now, [horseId]: "failed" }));
    }
  }, [granted, capture, requestConfig]);
  return { byHorse, read };
}

const RELATION = { owner: "owner", trainer: "trainer", barn_staff: "barn staff" };
export const personLabel = (person) => {
  const words = RELATION[person?.relation] || "";
  return words ? `${person?.name || "Member"} (${words})` : person?.name || "Member";
};
// A guardian is listed in a minor's place, but visit prep and document handoffs reach only the horse's owner, trainer
// and barn admin and managers (core/provider_visit_prep._still_connected, provider_document_handoffs._connected), so a
// guardian named there could never record or open anything. They are not offered.
export const nameable = (person) => !String(person?.relation || "").startsWith("guardian_of_");
