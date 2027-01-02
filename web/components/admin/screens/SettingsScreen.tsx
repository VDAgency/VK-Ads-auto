"use client";

import type { AdminMe } from "@/lib/adminApi";
import { routeHash, type SettingsTab } from "@/lib/adminRoute";

import { AccessSettings } from "../settings/AccessSettings";
import { AdAccounts } from "../settings/AdAccounts";
import { DefaultMethod } from "../settings/DefaultMethod";
import { DeliveryChannels } from "../settings/DeliveryChannels";
import { SenlerSection } from "../settings/SenlerSection";
import { Tabs } from "../ui/Tabs";

export function SettingsScreen({
  tab,
  me,
  onMeChange,
}: {
  tab: SettingsTab;
  me: AdminMe;
  onMeChange: () => Promise<void>;
}) {
  return (
    <>
      <Tabs
        label="Настройки"
        tour="settings-tabs"
        active={tab}
        items={[
          { key: "access", label: "Вход", href: routeHash.settings() },
          {
            key: "connection",
            label: "Способ подключения",
            href: routeHash.settings("connection"),
          },
          { key: "accounts", label: "Рекламные кабинеты", href: routeHash.settings("accounts") },
          {
            key: "channels",
            label: "Telegram, kotbot, Senler",
            href: routeHash.settings("channels"),
          },
        ]}
      />
      {tab === "access" ? <AccessSettings me={me} onMeChange={onMeChange} /> : null}
      {tab === "connection" ? <DefaultMethod /> : null}
      {tab === "accounts" ? <AdAccounts /> : null}
      {tab === "channels" ? (
        <>
          <DeliveryChannels />
          <div className="adm-spaced">
            <SenlerSection />
          </div>
        </>
      ) : null}
    </>
  );
}
