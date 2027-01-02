"use client";

import { useEffect, useRef, type ReactNode } from "react";

import { TourRestart } from "@/components/tour/TourButtons";
import { routeHash } from "@/lib/adminRoute";

import { SurfacesReference } from "../SurfacesReference";

type Topic = { key: string; title: string; body: ReactNode };

const TOPICS: Topic[] = [
  {
    key: "overview",
    title: "С чего начинать день",
    body: (
      <>
        <p>
          Откройте <a href={routeHash.overview()}>Обзор</a>. Сверху список дел: что сломалось, что
          ждёт вашего решения, что готово к запуску. У каждого дела есть кнопка, она ведёт сразу в
          нужное место. Список пуст, значит срочного нет.
        </p>
        <p>Путь клиента всегда один и тот же:</p>
        <ol className="adm-help__steps">
          <li>Отправьте клиенту анкету или добавьте его сами.</li>
          <li>Проверьте ответы. Исправить их можно в любой момент.</li>
          <li>Подключите рекламный кабинет.</li>
          <li>Создайте кампанию. Показы при этом ещё выключены.</li>
          <li>Включите показы на странице кампании.</li>
          <li>Следите за результатами в аналитике.</li>
        </ol>
      </>
    ),
  },
  {
    key: "clients",
    title: "Клиенты",
    body: (
      <>
        <p>
          <strong>Анкета.</strong> Отправьте ссылку в Telegram или на почту. Если отправить не
          получилось, панель покажет текст, который можно переслать самому.
        </p>
        <p>
          <strong>Подключение.</strong> Способов несколько: через kotbot, ключами клиента, через
          агентство или по кнопке «Разрешить». Недоступные показаны серым, рядом написана причина.
        </p>
        <p>
          <strong>Ключи на проверке.</strong> Пришли ключи, но номер рекламного кабинета не тот,
          который ждали. Сравните номера и подтвердите или откажитесь.
        </p>
        <p>
          <strong>Возможный дубль.</strong> Один человек мог заполнить анкету дважды с разными
          контактами. Сравните карточки: их можно объединить или отметить, что это разные люди.
        </p>
        <p>
          <strong>Архив.</strong> Убирает клиента из работы, данные остаются. Удалить навсегда можно
          только из архива.
        </p>
      </>
    ),
  },
  {
    key: "ads",
    title: "Реклама",
    body: (
      <>
        <p>
          Создание и включение разделены, чтобы деньги не начали тратиться случайно. Новая кампания
          ждёт с выключенными показами, пока вы не нажмёте «Включить показы».
        </p>
        <dl className="adm-facts">
          <div>
            <dt>Создана, показы выключены</dt>
            <dd>Деньги не тратятся, ждёт вас</dd>
          </div>
          <div>
            <dt>На проверке VK</dt>
            <dd>Показы включены, VK проверяет объявление</dd>
          </div>
          <div>
            <dt>Показы идут</dt>
            <dd>Реклама работает, деньги тратятся</dd>
          </div>
          <div>
            <dt>Остановлена</dt>
            <dd>Деньги не тратятся, можно включить снова</dd>
          </div>
          <div>
            <dt>Ошибка</dt>
            <dd>Кампания не создалась, попробуйте заново из анкеты</dd>
          </div>
        </dl>
      </>
    ),
  },
  {
    key: "analytics",
    title: "Аналитика",
    body: (
      <>
        <p>
          Выберите период, клиента или кампанию: все числа на странице пересчитаются. Ссылкой на
          такой отчёт можно поделиться с тем, у кого есть вход в панель.
        </p>
        <p>
          <strong>Пока нет данных</strong> означает, что VK ещё ничего не прислал, а не что показов
          ноль. <strong>Неполные данные</strong>: за часть дней статистики не хватает.
        </p>
      </>
    ),
  },
  {
    key: "settings",
    title: "Настройки",
    body: (
      <p>
        Здесь почта и пароль для входа, способ подключения для новых клиентов, список рекламных
        кабинетов и состояние Telegram, kotbot и Senler. Войти в Telegram-аккаунт и kotbot можно
        только в боте: /link_userbot и /link_kotbot.
      </p>
    ),
  },
];

export function HelpScreen({ topic }: { topic: string | null }) {
  const ref = useRef<HTMLDivElement>(null);

  // Пришли по «?» из раздела: сразу показываем его часть.
  useEffect(() => {
    if (!topic) return;
    const heading = Array.from(ref.current?.querySelectorAll("h2") ?? []).find(
      (item) => item.dataset.topic === topic,
    );
    heading?.focus({ preventScroll: true });
    heading?.scrollIntoView({ block: "start" });
  }, [topic]);

  return (
    <div className="adm-guide" ref={ref}>
      <TourRestart />
      {TOPICS.map((item) => (
        <section key={item.key}>
          <h2 tabIndex={-1} data-topic={item.key}>
            {item.title}
          </h2>
          {item.body}
        </section>
      ))}
      <section>
        <h2>Куда можно вести рекламу</h2>
        <p>
          Это место берётся из ответа «Куда привлекаем» в анкете. Чтобы сменить его, исправьте
          ответ.
        </p>
        <SurfacesReference />
      </section>
    </div>
  );
}
