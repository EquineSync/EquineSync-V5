import PersonalDashboard from "./PersonalDashboard";
import { SharedTackSetupsCard } from "../../components/TackSetupsCard";

export default function RiderDashboard() {
  // FF-25-R003 (tack_setups): setups a trainer shared with this rider; renders nothing when off.
  return <><SharedTackSetupsCard /><PersonalDashboard profile="rider" /></>;
}
