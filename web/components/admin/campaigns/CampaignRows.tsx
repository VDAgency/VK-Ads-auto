import { STATUS_RU, type CampaignRow } from "@/lib/adminApi";
import { routeHash } from "@/lib/adminRoute";
import { humanDate } from "@/lib/humanDate";

import { StatusBadge } from "../ui/Badge";
import { Row } from "../ui/Row";

export function CampaignRows({
  items,
  withClient = true,
}: {
  items: CampaignRow[];
  withClient?: boolean;
}) {
  return (
    <div className="adm-list" data-tour="campaigns-list">
      {items.map((campaign) => (
        <Row
          key={campaign.id}
          title={
            withClient
              ? `${campaign.client_name || "Клиент без имени"}, кампания №${campaign.id}`
              : `Кампания №${campaign.id}`
          }
          subtitle={[
            `создана ${humanDate(campaign.created_at)}`,
            `анкета №${campaign.brief_id}`,
            campaign.ad_account_title
              ? `рекламный кабинет «${campaign.ad_account_title}»`
              : "рекламный кабинет не указан",
          ].join(" · ")}
          href={routeHash.campaign(campaign.id)}
          side={
            campaign.status in STATUS_RU ? (
              <StatusBadge status={campaign.status} inVk={campaign.in_vk} />
            ) : undefined
          }
        />
      ))}
    </div>
  );
}
