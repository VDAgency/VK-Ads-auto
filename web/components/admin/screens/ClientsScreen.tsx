"use client";

import { useEffect, useState } from "react";

import { contactLine, type ClientRow, type Paged } from "@/lib/adminApi";
import { plural } from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { AddClient } from "../clients/AddClient";
import { SendForm } from "../clients/SendForm";
import { Badge, ConnectionBadge } from "../ui/Badge";
import { EmptyState } from "../ui/EmptyState";
import { ErrorState } from "../ui/ErrorState";
import { Pager } from "../ui/Pager";
import { Row } from "../ui/Row";
import { SkeletonRows } from "../ui/Skeleton";
import { Tabs } from "../ui/Tabs";

const PER_PAGE = 20;
const SEARCH_DELAY_MS = 300;
const STATUSES = ["active", "duplicates", "archived"] as const;

// Запрос переживает переход в карточку и обратно, но в адрес не попадает: там имена людей.
let rememberedQuery = "";

export function ClientsScreen({ filter }: { filter: URLSearchParams }) {
  const status = STATUSES.find((item) => item === filter.get("status")) ?? "active";
  const page = Math.max(1, Number(filter.get("page")) || 1);
  const adding = filter.get("add");
  const [typed, setTyped] = useState(rememberedQuery);
  const [query, setQuery] = useState(rememberedQuery);

  useEffect(() => {
    if (typed.trim() === query) return;
    const timer = setTimeout(() => {
      rememberedQuery = typed.trim();
      setQuery(rememberedQuery);
      // Другой запрос — другой список: со второй страницы результатов начинать нельзя.
      if (page > 1) location.hash = routeHash.clients({ status: statusParam(status) });
    }, SEARCH_DELAY_MS);
    return () => clearTimeout(timer);
  }, [typed, query, page, status]);

  const params = new URLSearchParams({ status, page: String(page), per_page: String(PER_PAGE) });
  if (query) params.set("q", query);
  const [state, reload] = useAdminResource<Paged<ClientRow>>(`/clients?${params}`, { keep: true });

  // Страницы с таким номером уже нет (клиентов стало меньше): показываем последнюю.
  const lastPage =
    state.status === "ready" && state.data.page === page && state.data.total > 0
      ? state.data.pages
      : page;
  useEffect(() => {
    if (page > lastPage)
      location.replace(routeHash.clients({ status: statusParam(status), page: lastPage }));
  }, [page, lastPage, status]);

  return (
    <>
      <div className="adm-toolbar">
        <input
          className="adm-search"
          type="search"
          value={typed}
          onChange={(event) => setTyped(event.target.value)}
          placeholder="Имя, почта, телефон или @имя"
          aria-label="Поиск клиента"
          data-tour="clients-search"
        />
        <a
          className="btn btn--primary"
          href={routeHash.clients({ add: "form" })}
          data-tour="clients-send-form"
        >
          Отправить анкету
        </a>
        <a className="btn" href={routeHash.clients({ add: "client" })} data-tour="clients-add">
          Добавить без анкеты
        </a>
        <a className="btn btn--ghost" href={routeHash.briefs()}>
          Все анкеты
        </a>
      </div>

      {adding === "form" ? <SendForm closeHref={routeHash.clients()} /> : null}
      {adding === "client" ? <AddClient closeHref={routeHash.clients()} /> : null}

      <Tabs
        label="Какие клиенты показаны"
        tour="clients-filter"
        active={status}
        items={[
          { key: "active", label: "В работе", href: routeHash.clients() },
          {
            key: "duplicates",
            label: "Возможные дубли",
            href: routeHash.clients({ status: "duplicates" }),
          },
          { key: "archived", label: "Архив", href: routeHash.clients({ status: "archived" }) },
        ]}
      />

      {state.status === "loading" ? <SkeletonRows /> : null}
      {state.status === "error" ? <ErrorState error={state.error} onRetry={reload} /> : null}
      {state.status === "ready" ? (
        <>
          <p className="visually-hidden" role="status">
            {`Найдено: ${plural(state.data.total, "клиент", "клиента", "клиентов")}`}
          </p>
          {state.data.items.length ? (
            <div className="adm-list" data-tour="clients-list">
              {state.data.items.map((client) => (
                <ClientItem key={client.id} client={client} />
              ))}
            </div>
          ) : (
            <NoClients
              status={status}
              query={query}
              onReset={() => {
                rememberedQuery = "";
                setTyped("");
                setQuery("");
              }}
            />
          )}
          <Pager
            page={state.data.page}
            pages={state.data.pages}
            hash={(next) => routeHash.clients({ status: statusParam(status), page: next })}
          />
        </>
      ) : null}
    </>
  );
}

function statusParam(status: string): string | null {
  return status === "active" ? null : status;
}

function ClientItem({ client }: { client: ClientRow }) {
  const contacts = contactLine(client);
  return (
    <Row
      title={client.display_name}
      // Без имени контакт уже стоит в заголовке.
      subtitle={[
        contacts !== client.display_name ? contacts : null,
        client.brief_count
          ? plural(client.brief_count, "анкета", "анкеты", "анкет")
          : "анкеты ещё нет",
      ]
        .filter(Boolean)
        .join(" · ")}
      href={routeHash.client(client.id)}
      side={
        <>
          {client.possible_duplicate_of_id != null ? (
            <Badge tone="warn">Возможен дубль</Badge>
          ) : null}
          {client.archived ? (
            <Badge>В архиве</Badge>
          ) : (
            <ConnectionBadge
              state={client.connection_state}
              title={`Рекламный кабинет: ${client.connection_state_title.toLowerCase()}`}
            />
          )}
        </>
      }
    />
  );
}

function NoClients({
  status,
  query,
  onReset,
}: {
  status: string;
  query: string;
  onReset: () => void;
}) {
  if (query) {
    return (
      <EmptyState
        title={`По запросу «${query}» никого нет.`}
        description={
          status === "archived"
            ? "Ищем только в архиве."
            : "Проверьте написание или поищите в архиве."
        }
        action={{ label: "Сбросить поиск", onClick: onReset }}
      />
    );
  }
  if (status === "archived") return <EmptyState title="Архив пуст." />;
  if (status === "duplicates") {
    return (
      <EmptyState
        title="Возможных дублей нет."
        description="Если два клиента совпадут по контактам, оба появятся здесь."
      />
    );
  }
  return (
    <EmptyState
      title="Клиентов пока нет."
      description="Отправьте анкету или добавьте клиента сами."
      action={{ label: "Отправить анкету", href: routeHash.clients({ add: "form" }) }}
    />
  );
}
