// Один словарь бейджей на всю панель: одно состояние — один цвет и одна подпись.

import type { ReactNode } from "react";

import { HEALTH_RU, STATUS_RU } from "@/lib/adminApi";

export type BadgeTone = "neutral" | "accent" | "warn" | "danger";

export function Badge({ tone = "neutral", children }: { tone?: BadgeTone; children: ReactNode }) {
  return <span className={tone === "neutral" ? "badge" : `badge badge--${tone}`}>{children}</span>;
}

const STATUS_TONE: Record<string, BadgeTone> = {
  prepared: "warn",
  launched: "accent",
  moderation: "warn",
  failed: "danger",
  active: "accent",
};

export function StatusBadge({ status, inVk = true }: { status: string; inVk?: boolean }) {
  if (status === "prepared" && !inVk) return <Badge>Подготовлена, в VK не создана</Badge>;
  return <Badge tone={STATUS_TONE[status]}>{STATUS_RU[status] ?? "Неизвестно"}</Badge>;
}

const HEALTH_TONE: Record<string, BadgeTone> = {
  healthy: "accent",
  ok: "accent",
  unauthorized: "danger",
  error: "warn",
};

export function HealthBadge({ health }: { health: string }) {
  return <Badge tone={HEALTH_TONE[health]}>{HEALTH_RU[health] ?? "Неизвестно"}</Badge>;
}

const CONNECTION_TONE: Record<string, BadgeTone> = {
  connected: "accent",
  review: "warn",
  attention: "danger",
};

export function ConnectionBadge({ state, title }: { state: string; title: string }) {
  return <Badge tone={CONNECTION_TONE[state]}>{title}</Badge>;
}
