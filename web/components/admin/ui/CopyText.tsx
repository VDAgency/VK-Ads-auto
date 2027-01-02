"use client";

import { useRef, useState } from "react";

/** Текст, который нужно отправить самому: видно целиком, копируется одной кнопкой. */
export function CopyText({ label, text }: { label: string; text: string }) {
  const areaRef = useRef<HTMLTextAreaElement>(null);
  const [state, setState] = useState<"idle" | "done" | "failed">("idle");

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setState("done");
    } catch {
      // Браузер не дал доступ к буферу: выделяем, останется нажать Ctrl+C.
      areaRef.current?.select();
      setState("failed");
    }
  }

  return (
    <div className="form-field adm-copy">
      <label>
        {label}
        <textarea
          ref={areaRef}
          readOnly
          rows={Math.min(8, text.split("\n").length + 2)}
          value={text}
        />
      </label>
      <button className="btn" type="button" onClick={() => void copy()}>
        Скопировать текст
      </button>
      <span className="adm-copy__state" role="status">
        {state === "done" ? "Скопировано" : null}
        {state === "failed" ? "Текст выделен, нажмите Ctrl+C" : null}
      </span>
    </div>
  );
}
