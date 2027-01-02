"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ContactLink } from "@/components/client/ContactLink";
import { Skeleton } from "@/components/client/LoadState";
import { routeHash } from "@/lib/adminRoute";
import { ApiError, apiFetch } from "@/lib/api";
import { forgetLinkToken } from "@/lib/linkToken";
import { goToLogin } from "@/lib/login";
import { announceReady, insideTelegram } from "@/lib/telegram";

type Screen = "loading" | "guest" | "stale" | "outside" | "closed" | "offline";

// Кнопки входа ведут на форму, а не в личный кабинет: в браузере могла остаться сессия
// другого человека, и она открылась бы без вопроса.
const HOME = { operator: "/admin.html", client: "/cabinet.html" } as const;

/** Бот открывает оператору карточку клиента: `/app?client=12`. */
function homeOf(role: keyof typeof HOME): string {
  const client = new URLSearchParams(location.search).get("client") ?? "";
  return role === "operator" && /^\d+$/.test(client)
    ? HOME.operator + routeHash.client(Number(client))
    : HOME[role];
}

/** Забрать данные Telegram из адреса. Это пропуск: в адресе и в истории он не остаётся. */
function takeInitData(): string | null {
  const data = new URLSearchParams(location.hash.slice(1)).get("tgWebAppData");
  if (location.hash) history.replaceState(null, "", location.pathname + location.search);
  return data;
}

async function opens(path: string): Promise<boolean> {
  try {
    await apiFetch(path);
    return true;
  } catch (error) {
    if (error instanceof ApiError) return false;
    throw error;
  }
}

/**
 * Вход мини-приложения. Кто перед нами, решает ядро по данным Telegram: оно ставит cookie
 * своей роли и стирает чужую. Готовую сессию берём, только когда данных нет (страницу
 * обновили): с данными другого аккаунта она открыла бы чужой личный кабинет.
 */
export function MiniApp({ contactUrl }: { contactUrl: string | null }) {
  const [screen, setScreen] = useState<Screen>("loading");
  const initData = useRef<string | null>(null);

  const enter = useCallback(async () => {
    setScreen("loading");
    try {
      if (initData.current) {
        const { role } = await apiFetch<{ role: "operator" | "client" | "guest" }>(
          "/miniapp/auth",
          {
            method: "POST",
            body: JSON.stringify({ init_data: initData.current }),
          },
        );
        if (role === "guest") setScreen("guest");
        else location.replace(homeOf(role));
        return;
      }
      if (await opens("/admin/me")) location.replace(homeOf("operator"));
      else if (await opens("/cabinet")) location.replace(HOME.client);
      else setScreen(insideTelegram() ? "stale" : "outside");
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) setScreen("stale");
      else if (error instanceof ApiError && error.status === 403) setScreen("closed");
      else setScreen("offline");
    }
  }, []);

  useEffect(() => {
    // Ссылка из письма могла остаться от другого человека: сюда входят не по ней.
    forgetLinkToken();
    // В строгом режиме React эффект идёт дважды, а адрес к этому моменту уже пуст.
    initData.current ??= takeInitData();
    announceReady();
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void enter();
  }, [enter]);

  return (
    <div className="cab">
      <header className="cab-header">
        <div className="cab-header__inner">
          <span className="cab-brand">
            VK Ads <span className="cab-brand__dot">Auto</span>
          </span>
          {contactUrl ? <ContactLink className="btn cab-contact" href={contactUrl} /> : null}
        </div>
      </header>
      <main className="cab-main">
        <div className="cab-narrow" aria-live="polite">
          {screen === "loading" ? (
            <section className="cab-card">
              <h1 className="cab-app__title">Входим…</h1>
              <Skeleton lines={3} />
            </section>
          ) : null}

          {screen === "guest" ? (
            <>
              <section className="cab-card">
                <h1 className="cab-app__title">Запустим рекламу ВКонтакте</h1>
                <p>
                  Ответьте на вопросы анкеты. По ответам настроим рекламу, специалист проверит её.
                </p>
                <div className="cab-actions">
                  <a className="btn btn--primary" href="/brief-individual.html">
                    Заполнить анкету
                  </a>
                  <a className="btn" href="/brief-community.html">
                    Анкета для бизнеса
                  </a>
                </div>
              </section>
              <section className="cab-card">
                <h2>Уже заполняли анкету?</h2>
                <p>
                  Войдите по почте и подключите Telegram в разделе «Профиль». В следующий раз войдём
                  сами.
                </p>
                <button className="btn" type="button" onClick={() => goToLogin("1", "#profile")}>
                  Войти
                </button>
              </section>
            </>
          ) : null}

          {screen === "stale" ? (
            <section className="cab-card">
              <h1 className="cab-app__title">Откройте приложение заново</h1>
              <p>
                Данные для входа устарели. Закройте это окно и откройте приложение из бота ещё раз.
              </p>
              <p>Если не помогло, войдите по почте.</p>
              <button className="btn" type="button" onClick={() => goToLogin()}>
                Войти по почте
              </button>
            </section>
          ) : null}

          {screen === "outside" ? (
            <section className="cab-card">
              <h1 className="cab-app__title">Эта страница работает в Telegram</h1>
              <p>
                Откройте её кнопкой в нашем боте. В браузере войдите по почте или заполните анкету.
              </p>
              <div className="cab-actions">
                <button className="btn btn--primary" type="button" onClick={() => goToLogin()}>
                  Войти по почте
                </button>
                <a className="btn" href="/brief-individual.html">
                  Заполнить анкету
                </a>
              </div>
            </section>
          ) : null}

          {screen === "closed" ? (
            <section className="cab-card">
              <h1 className="cab-app__title">Личный кабинет закрыт</h1>
              <p>Чтобы продолжить работу, напишите специалисту.</p>
              {contactUrl ? (
                <ContactLink className="btn btn--primary" href={contactUrl} />
              ) : (
                <a className="btn" href="/kontakty.html">
                  Контакты
                </a>
              )}
            </section>
          ) : null}

          {screen === "offline" ? (
            <section className="cab-card" role="alert">
              <h1 className="cab-app__title">Войти не получилось</h1>
              <p>Проверьте интернет и попробуйте ещё раз. Можно войти и по почте.</p>
              <div className="cab-actions">
                <button className="btn btn--primary" type="button" onClick={() => void enter()}>
                  Повторить
                </button>
                <button className="btn" type="button" onClick={() => goToLogin()}>
                  Войти по почте
                </button>
              </div>
            </section>
          ) : null}
        </div>
      </main>
    </div>
  );
}
