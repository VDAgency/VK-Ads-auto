"use client";

import type { ReactNode } from "react";

import { useAction } from "@/lib/adminAction";

import { Dialog } from "./Dialog";
import { Notice } from "./Notice";

/**
 * Подтверждение важного действия. Отказ остаётся в окне: видно, что ничего не произошло,
 * и можно повторить.
 */
export function ConfirmDialog({
  title,
  children,
  confirmLabel,
  busyLabel,
  danger = false,
  disabled = false,
  onConfirm,
  onClose,
}: {
  title: string;
  children: ReactNode;
  confirmLabel: string;
  busyLabel: string;
  danger?: boolean;
  disabled?: boolean;
  /** Само действие; окно закрывает вызывающий, когда оно удалось. */
  onConfirm: () => Promise<void>;
  onClose: () => void;
}) {
  const { busy, message, run } = useAction();

  return (
    <Dialog title={title} onClose={onClose} locked={busy}>
      <form
        className="adm-confirm"
        onSubmit={(event) => {
          event.preventDefault();
          if (!disabled) void run(onConfirm);
        }}
      >
        {children}
        <Notice message={message} />
        <div className="adm-actions">
          <button
            className={danger ? "btn btn--danger" : "btn btn--primary"}
            type="submit"
            disabled={busy || disabled}
          >
            {busy ? busyLabel : confirmLabel}
          </button>
          <button className="btn" type="button" disabled={busy} onClick={onClose}>
            Отмена
          </button>
        </div>
      </form>
    </Dialog>
  );
}
