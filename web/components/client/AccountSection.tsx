"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { LoadError, Skeleton } from "@/components/client/LoadState";
import { ApiError, apiFetch, withToken, type ClientConnection } from "@/lib/api";
import { goToLogin } from "@/lib/login";
import { insideTelegram, openOutside } from "@/lib/telegram";
import { useLoad } from "@/lib/useLoad";

/** Итог возврата со страницы VK (`/cabinet.html?connect=<код>`, `core/api/v1/vk_callback.py`). */
const CONNECT_RESULT: Record<string, string> = {
  login: "Чтобы закончить подключение, нажмите «Разрешить» ещё раз.",
  denied: "Вы не дали доступ. Если передумали, нажмите «Разрешить» ещё раз.",
  expired: "Прошло слишком много времени. Нажмите «Разрешить» ещё раз.",
  other_session:
    "Подключение начинали под другим входом. Проверьте, что вошли под своей почтой, и нажмите «Разрешить» ещё раз.",
  bad_keys: "VK не подтвердил доступ. Попробуйте ещё раз или напишите специалисту.",
  token_limit: "VK больше не выдаёт доступ к этому рекламному кабинету. Напишите специалисту.",
  other_client:
    "Этот рекламный кабинет уже подключён другому клиенту. Проверьте, что вошли в VK под своим аккаунтом, или напишите специалисту.",
  vk_unavailable: "VK сейчас не отвечает. Попробуйте ещё раз через несколько минут.",
  needs_operator: "Этот рекламный кабинет должен подключить специалист. Мы ему уже сообщили.",
};

function refusal(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Нет связи с сервером. Проверьте интернет и попробуйте ещё раз.";
  }
  if (error.status === 401) return "Вход больше не действует. Обновите страницу и войдите ещё раз.";
  if (error.status === 403) return "Личный кабинет закрыт, напишите специалисту.";
  // Тексты отказов ядро пишет для клиента, свои варианты разошлись бы с ними.
  const message = (error.detail as { message?: unknown } | undefined)?.message;
  return typeof message === "string" ? message : "Не получилось подключить. Попробуйте позже.";
}

/** Раздел «Рекламный кабинет»: состояние, ввод ключей, «Разрешить». */
export function AccountSection({
  connectResult,
  token,
}: {
  connectResult: string | null;
  token: string | null;
}) {
  const { data, setData, error, reload } = useLoad(
    useCallback(() => apiFetch<ClientConnection>(withToken("/cabinet/connection", token)), [token]),
  );
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [done, setDone] = useState(false);
  const keyRef = useRef<HTMLInputElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);

  // На время проверки поля и кнопка выключены, и фокус с них слетает.
  useEffect(() => {
    if (busy) return;
    if (problem) keyRef.current?.focus();
    else if (done) titleRef.current?.focus();
  }, [busy, problem, done]);

  async function sendKeys(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const clientId = String(values.get("client_id") ?? "").trim();
    const clientSecret = String(values.get("client_secret") ?? "").trim();
    if (!clientId || !clientSecret) {
      setProblem("Вставьте оба ключа: client_id и client_secret.");
      return;
    }
    setProblem("");
    setBusy(true);
    try {
      setData(
        await apiFetch<ClientConnection>(withToken("/cabinet/connection/keys", token), {
          method: "POST",
          body: JSON.stringify({ client_id: clientId, client_secret: clientSecret }),
        }),
      );
      form.reset();
      setDone(true);
    } catch (failure) {
      // VK показывает секрет всего 10 минут: при сбое связи взять его снова может быть негде.
      // Отказ по самим ключам поля очищает, эта пара уже не пригодится.
      if (failure instanceof ApiError && failure.status < 500) form.reset();
      setProblem(refusal(failure));
    }
    setBusy(false);
  }

  async function allow() {
    setProblem("");
    setBusy(true);
    try {
      const { url } = await apiFetch<{ url: string }>(
        withToken("/cabinet/connection/oauth/start", token),
        {
          method: "POST",
        },
      );
      location.href = url;
      return;
    } catch (failure) {
      setProblem(refusal(failure));
    }
    setBusy(false);
  }

  // По ссылке из письма этот раздел закрыт, а без неё 401 означает конец сессии.
  if (token && error instanceof ApiError && error.status === 401) {
    return (
      <section className="cab-card" aria-labelledby="acc-title">
        <h2 id="acc-title">Войдите по паролю</h2>
        <p className="cab-card__sub">
          Вы открыли личный кабинет по ссылке из письма. Рекламный кабинет видно только после входа
          по паролю: так доступ к нему не попадёт к чужим.
        </p>
        <button className="btn btn--primary" type="button" onClick={() => goToLogin()}>
          Войти по паролю
        </button>
      </section>
    );
  }

  const resultText =
    connectResult === null || connectResult === "connected"
      ? ""
      : (CONNECT_RESULT[connectResult] ??
        "Подключить не получилось. Попробуйте ещё раз или напишите специалисту.");

  return (
    <section className="cab-card" aria-labelledby="acc-title" data-tour="client-account">
      {resultText && !done ? (
        <div className="cab-warning" role="alert">
          {resultText}
        </div>
      ) : null}
      {error ? <LoadError error={error} onRetry={reload} /> : null}
      {!data && !error ? <Skeleton lines={4} /> : null}
      {data ? (
        <>
          <div aria-live="polite" data-tour="client-account-state">
            <h2 id="acc-title" ref={titleRef} tabIndex={-1}>
              {data.title}
            </h2>
            <p className="cab-card__sub">{data.hint}</p>
          </div>

          {data.cabinet_title || data.cabinet_number ? (
            <dl className="cab-contacts">
              {data.cabinet_title ? (
                <div>
                  <dt>Название</dt>
                  <dd>{data.cabinet_title}</dd>
                </div>
              ) : null}
              {data.cabinet_number ? (
                <div>
                  <dt>Номер</dt>
                  <dd>{data.cabinet_number}</dd>
                </div>
              ) : null}
            </dl>
          ) : null}

          {data.keys_expected ? (
            <>
              <div className="cab-howto" data-tour="client-keys-help">
                <h3>Где взять ключи</h3>
                <ol>
                  <li>
                    Войдите на ads.vk.ru и проверьте, что реквизиты заполнены. Компании заполняют их
                    в разделе «Бюджет», частные лица в разделе «Настройки».
                  </li>
                  <li>
                    Откройте «Настройки», затем «Доступ к API», и нажмите «Запросить доступ к API».
                  </li>
                  <li>
                    Когда доступ откроют, там же появятся client_id и кнопка для получения
                    client_secret.
                  </li>
                  <li>
                    Сразу скопируйте client_secret: VK показывает его только 10 минут. Вставьте оба
                    ключа ниже.
                  </li>
                </ol>
                <a href="/instrukciya-vk-cabinet.html#klyuchi" target="_blank" rel="noopener">
                  Подробная инструкция
                </a>
              </div>

              <form
                autoComplete="off"
                noValidate
                onSubmit={(event) => void sendKeys(event)}
                data-tour="client-keys-form"
              >
                <div className="form-field">
                  <label htmlFor="key-id">client_id</label>
                  <input
                    id="key-id"
                    ref={keyRef}
                    name="client_id"
                    type="text"
                    autoComplete="off"
                    autoCapitalize="off"
                    spellCheck={false}
                    maxLength={255}
                    disabled={busy}
                  />
                </div>
                <div className="form-field">
                  <label htmlFor="key-secret">client_secret</label>
                  <input
                    id="key-secret"
                    name="client_secret"
                    type="password"
                    autoComplete="off"
                    maxLength={255}
                    disabled={busy}
                  />
                </div>
                <p className="cab-card__sub">
                  Ключи хранятся в зашифрованном виде. Они нужны, только чтобы вести вашу рекламу.
                </p>
                <button className="btn btn--primary" type="submit" disabled={busy}>
                  {busy ? "Проверяем ключи…" : "Подключить"}
                </button>
              </form>
            </>
          ) : null}

          {data.consent_expected ? (
            <div data-tour="client-consent">
              {insideTelegram() ? (
                <>
                  <p className="cab-card__sub">
                    Разрешение даётся на странице VK в обычном браузере. Там нужно будет войти в
                    личный кабинет ещё раз.
                  </p>
                  <button
                    className="btn btn--primary"
                    type="button"
                    onClick={() => openOutside("/cabinet.html#account")}
                  >
                    Открыть в браузере
                  </button>
                </>
              ) : (
                <button
                  className="btn btn--primary"
                  type="button"
                  disabled={busy}
                  onClick={() => void allow()}
                >
                  {busy ? "Открываем VK…" : "Разрешить"}
                </button>
              )}
            </div>
          ) : null}

          {done && !problem && !data.keys_expected ? (
            <div className="result ok show" role="status">
              Ключи приняты.
            </div>
          ) : null}
          {problem ? (
            <div className="result err show" role="alert">
              {problem}
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
