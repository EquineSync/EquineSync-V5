import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import useRegisteredEditor, { REVIEW_REQUIRED } from "./useRegisteredEditor";

export default function useFinanceEditor(options) {
  const [baseVersion, setBaseVersion] = useState("loading");
  const [sourceReview, setSourceReview] = useState(null);
  const restored = useRef(false);
  const editorRef = useRef(null);
  const refreshSource = useCallback(async (force = false, review = false) => {
    const editor = editorRef.current;
    if (!editor || editor.locked) return false;
    const current = editor.capture();
    try {
      const { data } = await api.get(`/editor-sources/${options.adapter}`, {
        ...editor.requestConfig, params: { ...(review ? { review: true } : {}), subject_id: options.subjectId || editor.barnId, record_id: options.recordId || undefined },
      });
      if (!current()) return false;
      if (!data?.source_version) throw new Error("The current source could not be verified.");
      if (review) { if (!Array.isArray(data.review)) throw new Error("Current values unavailable"); setSourceReview(data); }
      else if (force || !restored.current) { setBaseVersion(data.source_version); setSourceReview(null); }
      return data.source_version;
    } catch (error) {
      if (current()) editor.setError(typeof error?.response?.data?.detail === "string" ? error.response.data.detail : "The current source is unavailable. Retain your inputs and retry.");
      return false;
    }
  }, [options.adapter, options.subjectId, options.recordId]);
  const editor = useRegisteredEditor({ ...options, retainOnSuccess: typeof options.retainOnSuccess === "boolean" ? () => options.retainOnSuccess : options.retainOnSuccess, baseVersion, setBaseVersion,
    onRestore: (saved) => {
      restored.current = true; options.onRestore?.(saved);
      if (saved.baseVersion === REVIEW_REQUIRED) editorRef.current?.setError("Review the current saved information before trying again.");
    },
    onRejected: () => {
      restored.current = true; setSourceReview(null);
      options.onRestore?.({ form: options.form, baseVersion: REVIEW_REQUIRED });
    },
    onSuccess: async (...args) => {
      await options.onSuccess?.(...args);
      restored.current = false;
      await refreshSource(true);
    },
  });
  editorRef.current = editor;
  const capture = useCallback(() => editorRef.current.capture(), []);
  useEffect(() => { refreshSource(); }, [refreshSource, editor.requestConfig]);
  return { ...editor, capture, baseVersion, refreshSource, sourceReview,
    reviewSource: () => refreshSource(false, true),
    acceptReviewedSource: () => { if (editor.locked || editor.pending || !sourceReview?.source_version) return; setBaseVersion(sourceReview.source_version); setSourceReview(null); editor.setError(""); options.onRestore?.({ form: options.form }); },
    disabled: editor.disabled || baseVersion === "loading",
    execute: (action, data, reviewedVersion = baseVersion) => reviewedVersion === "loading" ? null : editor.execute(action, data, reviewedVersion),
  };
}
