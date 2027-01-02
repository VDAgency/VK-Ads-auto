"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import { AccountSection } from "@/components/client/AccountSection";
import { AnalyticsSection } from "@/components/client/AnalyticsSection";
import { ContactLink } from "@/components/client/ContactLink";
import { ClosedContext, LoadError, Skeleton } from "@/components/client/LoadState";
import { MaterialsSection } from "@/components/client/MaterialsSection";
import { PasswordForm } from "@/components/client/PasswordForm";
import { ProfileSection } from "@/components/client/ProfileSection";
import { ProgressSection } from "@/components/client/ProgressSection";
import { CLIENT_TOURS } from "@/components/tour/hints";
import { TourButton } from "@/components/tour/TourButtons";
import { TourHost } from "@/components/tour/TourHost";
import { ApiError, apiFetch, withToken, type CabinetView } from "@/lib/api";
import { forgetLinkToken, linkToken, takeLinkToken } from "@/lib/linkToken";
import { goToLogin } from "@/lib/login";
import { useUploads } from "@/lib/useUploads";

const SECTIONS = [
  { id: "progress", title: "Ход работы" },
  { id: "analytics", title: "Аналитика" },
  { id: "materials", title: "Материалы" },
  { id: "account", title: "Рекламный кабинет" },
  { id: "profile", title: "Профиль" },
] as const;

type SectionId = (typeof SECTIONS)[number]["id"];

/** Раздел живёт в адресе: работают «назад», закладка и ссылка из письма. */
function useSection(): SectionId {
  const hash = useSyncExternalStore(
    (notify) => {
      window.addEventListener("hashchange", notify);
      return () => window.removeEventListener("hashchange", notify);
    },
    () => location.hash.slice(1),
    () => "",
  );
  return SECTIONS.find((section) => section.id === hash)?.id ?? "progress";
}

/** Первое имя из ФИО: «Здравствуйте, Мария» теплее, чем полное ФИО. */
function firstName(fullName: string | null): string | null {
  if (!fullName) return null;
  const parts = fullName.trim().split(/\s+/);
  return parts.length >= 2 ? parts[1] : parts[0];
}

export function CabinetApp({ contactUrl }: { contactUrl: string | null }) {
  const section = useSection();
  const uploads = useUploads();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const shownSection = useRef<SectionId | null>(null);

  const [view, setView] = useState<CabinetView | null>(null);
  const [failure, setFailure] = useState<unknown>(null);
  const [closed, setClosed] = useState(false);
  const [connectResult, setConnectResult] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  // Рабочая ссылка из письма того клиента, чей личный кабинет показан (`lib/linkToken.ts`).
  const [token, setToken] = useState<string | null>(null);

  const load = useCallback(async (connecting = false) => {
    setFailure(null);
    const link = linkToken();
    try {
      const loaded = await apiFetch<CabinetView>(withToken("/cabinet", link));
      if (link && !loaded.link_valid) {
        forgetLinkToken();
        setNotice(
          "Ссылка из письма больше не действует. Открыт личный кабинет, в который вы уже вошли.",
        );
      }
      setView(loaded);
      setToken(loaded.link_valid ? link : null);
    } catch (error) {
      const status = error instanceof ApiError ? error.status : null;
      if (status === 401 || status === 403 || status === 404) forgetLinkToken();
      if (status === 403) setClosed(true);
      else if (status === 401 || status === 404) {
        goToLogin(connecting ? "connect" : link ? "link" : "1");
      } else setFailure(error);
    }
  }, []);

  useEffect(() => {
    takeLinkToken();
    const params = new URLSearchParams(location.search);
    const connect = params.get("connect");
    if (connect !== null) {
      // Код своё отработал: при обновлении страницы сообщение не должно повториться.
      params.delete("connect");
      const query = params.toString();
      history.replaceState(null, "", location.pathname + (query ? `?${query}` : ""));
      location.hash = "account";
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setConnectResult(connect);
    }
    void load(connect !== null);
  }, [load]);

  // Новый раздел: фокус и экран в начало, иначе после клика внизу виден его конец.
  useEffect(() => {
    if (!view) return;
    if (shownSection.current !== null && shownSection.current !== section) {
      headingRef.current?.focus();
      window.scrollTo(0, 0);
    }
    shownSection.current = section;
  }, [section, view]);

  async function logout() {
    try {
      await apiFetch("/cabinet/logout", { method: "POST" });
    } catch {
      setNotice("Выйти не получилось: нет связи с сервером. Попробуйте ещё раз.");
      return;
    }
    forgetLinkToken();
    location.href = "/";
  }

  function passwordSaved() {
    // Ссылка погашена вместе с прежними сессиями, дальше работает cookie.
    forgetLinkToken();
    setNotice("Пароль сохранён.");
    void load();
  }

  const onClosed = useCallback(() => setClosed(true), []);
  const needPassword = view !== null && !closed && !view.password_set && token !== null;
  const ready = view !== null && !closed && !needPassword;
  const name = firstName(view?.full_name ?? null);
  const title = SECTIONS.find((item) => item.id === section)?.title;

  return (
    <div className="cab">
      <a
        className="skip-link"
        href="#cab-main"
        onClick={(event) => {
          // Раздел живёт в том же `#`: обычный переход сбросил бы его на первый.
          event.preventDefault();
          document.getElementById("cab-main")?.focus();
        }}
      >
        Перейти к содержимому
      </a>

      <header className="cab-header">
        <div className="cab-header__inner">
          <Link className="cab-brand" href="/">
            VK Ads <span className="cab-brand__dot">Auto</span>
          </Link>
          {contactUrl ? <ContactLink className="btn cab-contact" href={contactUrl} /> : null}
          {ready ? <TourButton tour="client-tour-button" /> : null}
        </div>
        {ready ? (
          <nav className="cab-nav" aria-label="Разделы личного кабинета" data-tour="client-nav">
            {SECTIONS.map((item) => (
              <a
                href={`#${item.id}`}
                aria-current={item.id === section ? "page" : undefined}
                data-tour={`client-nav-${item.id}`}
                key={item.id}
              >
                {item.title}
              </a>
            ))}
          </nav>
        ) : null}
      </header>

      <main id="cab-main" className="cab-main" tabIndex={-1}>
        <div className="cab-narrow">
          {!view && !failure && !closed ? (
            <div className="cab-card">
              <Skeleton lines={6} />
            </div>
          ) : null}

          {failure ? (
            <div className="cab-card">
              <LoadError error={failure} onRetry={() => void load()} />
            </div>
          ) : null}

          {closed ? (
            <section className="cab-card cab-empty">
              <h1>Личный кабинет закрыт</h1>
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

          {needPassword && token ? (
            <>
              <h1>Задайте пароль</h1>
              <p className="lead">
                По нему вы будете входить в личный кабинет
                {view.email ? (
                  <>
                    {" "}
                    с почтой <strong>{view.email}</strong>
                  </>
                ) : null}
                . Если забудете, пришлём на почту ссылку для входа.
              </p>
              <div className="cab-card">
                <PasswordForm
                  token={token}
                  submitText="Сохранить и войти"
                  onSaved={passwordSaved}
                />
              </div>
            </>
          ) : null}

          {ready ? (
            <ClosedContext value={onClosed}>
              <h1 ref={headingRef} tabIndex={-1}>
                {section === "progress" ? (name ? `Здравствуйте, ${name}` : "Здравствуйте") : title}
              </h1>
              {token && section !== "profile" ? (
                <p className="cab-warning">
                  Вы вошли по ссылке из письма. В <a href="#profile">профиле</a> можно задать новый
                  пароль.
                </p>
              ) : null}
              {notice ? (
                <p className="cab-notice" role="status">
                  {notice}
                </p>
              ) : null}

              {section === "progress" ? <ProgressSection token={token} /> : null}
              {section === "analytics" ? <AnalyticsSection token={token} /> : null}
              {section === "materials" ? (
                <MaterialsSection token={token} uploads={uploads} />
              ) : null}
              {section === "account" ? (
                <AccountSection connectResult={connectResult} token={token} />
              ) : null}
              {section === "profile" ? (
                <ProfileSection
                  view={view}
                  token={token}
                  onPasswordSaved={passwordSaved}
                  onLogout={() => void logout()}
                />
              ) : null}
              <TourHost
                tours={CLIENT_TOURS}
                screen={section}
                home={{ screen: "progress", hash: "#progress" }}
                scope="cabinet"
                userId={view.client_id}
                seen={view.tours_seen}
                token={token}
              />
            </ClosedContext>
          ) : null}
        </div>
      </main>
    </div>
  );
}
