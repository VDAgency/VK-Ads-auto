"use client";

import { useCallback, useState } from "react";

import { BankDetailsBlock } from "@/components/client/BankDetailsBlock";
import { LoadError, Skeleton } from "@/components/client/LoadState";
import { PasswordForm } from "@/components/client/PasswordForm";
import { ReferralBlock } from "@/components/client/ReferralBlock";
import { TelegramBlock } from "@/components/client/TelegramBlock";
import { TourRestart } from "@/components/tour/TourButtons";
import { ApiError, apiFetch, withToken, type CabinetView, type ClientDiscount } from "@/lib/api";
import { useLoad } from "@/lib/useLoad";

/** «2027-01» → «январь 2027 г.» */
function monthName(month: string): string {
  return new Date(`${month}-15T12:00:00`).toLocaleDateString("ru-RU", {
    month: "long",
    year: "numeric",
  });
}

function DiscountsBlock({ token }: { token: string | null }) {
  const { data, error, reload } = useLoad(
    useCallback(
      () =>
        apiFetch<{ items: ClientDiscount[] }>(withToken("/cabinet/discounts", token)).then(
          (answer) => answer.items,
        ),
      [token],
    ),
  );
  return (
    <section className="cab-card" aria-labelledby="disc-title" data-tour="client-discounts">
      <h2 id="disc-title">Ваши скидки</h2>
      {error ? <LoadError error={error} onRetry={reload} /> : null}
      {!data && !error ? <Skeleton lines={2} /> : null}
      {data?.length === 0 ? (
        <p className="cab-card__sub">
          Скидок пока нет. Они появляются, когда по вашей ссылке приходит новый клиент.
        </p>
      ) : null}
      {data && data.length > 0 ? (
        <ul className="cab-rows">
          {data.map((discount) => (
            <li key={discount.id}>
              <span>
                <strong>{discount.percent}%</strong>
                <span className="muted">за {monthName(discount.month)}</span>
              </span>
              <span className={discount.status === "applied" ? "badge badge--accent" : "badge"}>
                {discount.status_title}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

/** Письмо со ссылкой: подтверждает почту и позволяет задать новый пароль. */
function MailLinkButton({ email, text }: { email: string; text: string }) {
  const [state, setState] = useState<"idle" | "busy" | "sent">("idle");
  const [problem, setProblem] = useState("");

  async function send() {
    setState("busy");
    setProblem("");
    try {
      await apiFetch("/cabinet/request-link", { method: "POST", body: JSON.stringify({ email }) });
      setState("sent");
    } catch (error) {
      setProblem(
        error instanceof ApiError && error.status === 429
          ? "Слишком часто. Подождите минуту и попробуйте ещё раз."
          : "Письмо не отправилось. Попробуйте ещё раз.",
      );
      setState("idle");
    }
  }

  if (state === "sent") {
    return (
      <p className="cab-bank-success" role="status">
        Письмо придёт на {email}. Шлём не чаще раза в 10 минут: если недавно уже писали, откройте
        прошлое письмо, ссылка в нём работает. Проверьте и папку «Спам».
      </p>
    );
  }
  return (
    <>
      <button className="btn" type="button" disabled={state === "busy"} onClick={() => void send()}>
        {state === "busy" ? "Отправляем…" : text}
      </button>
      {problem ? (
        <p className="cab-field-error" role="alert">
          {problem}
        </p>
      ) : null}
    </>
  );
}

/** Раздел «Профиль»: контакты, пароль, Telegram, скидки, реквизиты, выход. */
export function ProfileSection({
  view,
  token,
  onPasswordSaved,
  onLogout,
}: {
  view: CabinetView;
  token: string | null;
  onPasswordSaved: () => void;
  onLogout: () => void;
}) {
  const contacts = [
    { label: "Имя", value: view.full_name },
    { label: "Почта", value: view.email },
    { label: "Телефон", value: view.phone },
    { label: "Telegram", value: view.telegram },
  ].filter((line) => line.value);

  return (
    <>
      <section className="cab-card" aria-labelledby="contacts-title" data-tour="client-contacts">
        <h2 id="contacts-title">Ваши контакты</h2>
        {contacts.length > 0 ? (
          <dl className="cab-contacts">
            {contacts.map((line) => (
              <div key={line.label}>
                <dt>{line.label}</dt>
                <dd>{line.value}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="cab-card__sub">Контакты не указаны.</p>
        )}
        {view.email && !view.email_confirmed ? (
          <div className="cab-warning">
            <p>
              Почта не подтверждена. Откройте ссылку из нашего письма, чтобы мы точно знали, что
              адрес ваш. Остальное работает и без этого.
            </p>
            <MailLinkButton email={view.email} text="Прислать письмо ещё раз" />
          </div>
        ) : null}
        <p className="cab-card__sub">
          Чтобы изменить контакты, напишите специалисту. При смене почты Telegram отключится, его
          нужно будет подключить заново.
        </p>
      </section>

      <section className="cab-card" aria-labelledby="pw-title" data-tour="client-password">
        <h2 id="pw-title">Пароль</h2>
        <p className="cab-card__sub">
          После смены пароля Telegram отключится, а на других устройствах придётся войти заново.
        </p>
        {token ? (
          <PasswordForm token={token} submitText="Сохранить пароль" onSaved={onPasswordSaved} />
        ) : view.email ? (
          <>
            <p className="cab-card__sub">
              Новый пароль задают по ссылке из письма: откройте её и вернитесь в этот раздел.
            </p>
            <MailLinkButton email={view.email} text="Прислать ссылку для смены пароля" />
          </>
        ) : (
          <p className="cab-card__sub">Почта не указана, поэтому напишите специалисту.</p>
        )}
      </section>

      <TelegramBlock token={token} />
      <DiscountsBlock token={token} />
      {view.referral_url ? <ReferralBlock url={view.referral_url} /> : null}
      <BankDetailsBlock token={token} />

      <div className="cab-exit cab-actions">
        <TourRestart />
        <button className="btn" type="button" onClick={onLogout}>
          Выйти из личного кабинета
        </button>
      </div>
    </>
  );
}
