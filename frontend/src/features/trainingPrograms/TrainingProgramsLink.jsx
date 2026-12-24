import React from "react";
import { Link } from "react-router-dom";
import { can } from "../../lib/permissions";

// FF-13-R001: the way to the program editor from Training Sessions. TrainingWorkQueue shows it beside Training work,
// only once its own read of the program list answers: with the programs switch off (404), or a refusal, there is none,
// and no second read is made for it. Even then it shows only to someone the program routes let write (training:write,
// by role or delegation).
export default function TrainingProgramsLink({ user }) {
  if (!can(user, "training:write")) return null;
  return <Link to="/training/programs" className="btn-secondary" data-testid="training-programs-link">Programs</Link>;
}
