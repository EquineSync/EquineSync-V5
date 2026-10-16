import React, { useState } from "react";
import useCareEditor from "../hooks/useCareEditor";
import CareEditorStatus from "./CareEditorStatus";
export default function AccessStudentSelection({ name, children }) {
  const [studentId, setStudentId] = useState(() => new URLSearchParams(window.location.search).get("student") || "");
  const editor = useCareEditor({ name, subjectId: null, form: { studentId }, setForm: saved => setStudentId(saved.studentId || ""), label: "Student selection" });
  return <><CareEditorStatus editor={editor} />{children(studentId, id => editor.guardLeave(() => setStudentId(id)))}</>;
}
