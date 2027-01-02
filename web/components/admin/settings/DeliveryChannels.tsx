"use client";

// Состояние Telegram-аккаунта и kotbot. Вход в них остаётся в боте: там код из SMS и пароль
// не проходят через браузер.

import type { ChannelsOut, KotbotChannel, UserbotChannel } from "@/lib/adminApi";
import { useAdminResource } from "@/lib/useAdminResource";

import { Badge, type BadgeTone } from "../ui/Badge";
import { ErrorState } from "../ui/ErrorState";
import { Row } from "../ui/Row";
import { SkeletonRows } from "../ui/Skeleton";

type Line = { key: string; title: string; text: string; tone: BadgeTone; badge: string };

const ACCOUNT = "Telegram-аккаунт для рассылки анкет";

function telegramLines(channel: UserbotChannel): Line[] {
  const line = (text: string, tone: BadgeTone, badge: string): Line[] => [
    { key: "telegram", title: ACCOUNT, text, tone, badge },
  ];
  if (!channel.configured) {
    return line("На сервере не настроен. Анкеты уходят на почту.", "neutral", "Не настроен");
  }
  if (!channel.available) {
    return line(
      "Сервис не отвечает. Анкеты пока можно отправлять на почту.",
      "danger",
      "Не отвечает",
    );
  }
  if (!channel.sessions.length) {
    return line("Чтобы подключить, отправьте боту /link_userbot.", "neutral", "Не подключён");
  }
  return channel.sessions.map((session) => ({
    key: `telegram-${session.sender_id}`,
    title: `${ACCOUNT} ${session.phone_masked ?? `№${session.sender_id}`}`,
    ...(session.authorized
      ? { text: "Анкеты уходят с этого аккаунта.", tone: "accent" as const, badge: "Работает" }
      : session.unreachable
        ? {
            text: "Telegram сейчас недоступен с сервера. Попробуем снова сами.",
            tone: "warn" as const,
            badge: "Нет связи",
          }
        : {
            text: "Чтобы подключить, отправьте боту /link_userbot.",
            tone: "neutral" as const,
            badge: "Не подключён",
          }),
  }));
}

function kotbotLine(channel: KotbotChannel): Line {
  const line = (text: string, tone: BadgeTone, badge: string): Line => ({
    key: "kotbot",
    title: "kotbot",
    text,
    tone,
    badge,
  });
  if (!channel.configured) return line("На сервере не настроен.", "neutral", "Не настроен");
  return channel.healthy
    ? line("Можно создавать рекламные кабинеты.", "accent", "Работает")
    : line(
        "Не отвечает. Если это надолго, войдите заново: отправьте боту /link_kotbot.",
        "danger",
        "Не отвечает",
      );
}

export function DeliveryChannels() {
  const [state, reload] = useAdminResource<ChannelsOut>("/channels");

  if (state.status === "loading") return <SkeletonRows count={2} />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;

  return (
    <div className="adm-list" data-tour="channels-list">
      {[...telegramLines(state.data.userbot), kotbotLine(state.data.kotbot)].map((line) => (
        <Row
          key={line.key}
          title={line.title}
          subtitle={line.text}
          side={<Badge tone={line.tone}>{line.badge}</Badge>}
        />
      ))}
    </div>
  );
}
