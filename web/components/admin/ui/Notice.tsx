import type { Message } from "@/lib/adminAction";

/** Итог действия рядом с местом, где его нажали. Отказ объявляется сразу, успех тихо. */
export function Notice({ message }: { message: Message }) {
  return (
    <div role={message && !message.ok ? "alert" : "status"}>
      {message ? (
        <p className={`result show ${message.ok ? "ok" : "err"} adm-notice`}>{message.text}</p>
      ) : null}
    </div>
  );
}
