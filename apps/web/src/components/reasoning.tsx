"use client";

import ThoughtLine from "@/components/react-bits/ThoughtLine";

export function Reasoning({ text, streaming = false, showTimer = streaming }: {
  text: string;
  streaming?: boolean;
  showTimer?: boolean;
}) {
  if (!text.trim()) return null;
  return (
    <ThoughtLine
      label="생각 중…"
      doneLabel="생각 과정"
      working={streaming}
      showTimer={showTimer}
      steps={[text]}
      collapseOnSettle
      fontSize={14}
      className="ana-thought-line min-w-0 max-w-full"
    />
  );
}
