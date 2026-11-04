import React, { useEffect, useState } from "react";
import { api } from "../lib/api";
import { OwnerTackCard } from "./OwnerTackCard";
import { RecurringOrdersCard } from "./RecurringSuppliesCard";

// Founder B7-5: a minor reads their own tack and recurring orders; their guardian keeps them. A minor who rides and has no
// horse has no Owner Portal, so the lists are on their dashboard, and only the ones with something on them.
const listed = async (capabilities, list) => {
  const { data: caps } = await api.get(capabilities);
  if (!caps?.enabled || !caps.read_only) return false;
  const { data } = await api.get(list);
  return Array.isArray(data) && data.length > 0;
};

export default function MinorRiderLists() {
  const [show, setShow] = useState({ tack: false, orders: false });
  useEffect(() => {
    let live = true;
    const reveal = (key) => (yes) => { if (live && yes) setShow((was) => ({ ...was, [key]: true })); };
    listed("/owner-tack/capabilities", "/owner-tack").then(reveal("tack")).catch(() => {});
    listed("/consumable-recommendations/capabilities", "/recurring-orders").then(reveal("orders")).catch(() => {});
    return () => { live = false; };
  }, []);
  return <>
    {show.tack && <OwnerTackCard />}
    {show.orders && <RecurringOrdersCard />}
  </>;
}
