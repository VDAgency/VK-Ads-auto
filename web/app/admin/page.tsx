"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { AdminShell } from "@/components/admin/AdminShell";
import { LoginScreen } from "@/components/admin/LoginScreen";
import { ResetPassword } from "@/components/admin/ResetPassword";
import { AnalyticsScreen } from "@/components/admin/screens/AnalyticsScreen";
import { BriefsScreen } from "@/components/admin/screens/BriefsScreen";
import { CampaignScreen } from "@/components/admin/screens/CampaignScreen";
import { CampaignsScreen } from "@/components/admin/screens/CampaignsScreen";
import { ClientScreen } from "@/components/admin/screens/ClientScreen";
import { ClientsScreen } from "@/components/admin/screens/ClientsScreen";
import { HelpScreen } from "@/components/admin/screens/HelpScreen";
import { LaunchScreen } from "@/components/admin/screens/LaunchScreen";
import { OverviewScreen } from "@/components/admin/screens/OverviewScreen";
import { SettingsScreen } from "@/components/admin/screens/SettingsScreen";
import { PANEL_TOURS } from "@/components/tour/hints";
import { TourHost } from "@/components/tour/TourHost";
import { adminFetch, adminSend, onSessionExpired, type AdminMe } from "@/lib/adminApi";
import { ApiError } from "@/lib/api";
import { parseRoute, routeHash, type Route } from "@/lib/adminRoute";
import { retryFailed } from "@/lib/useAdminResource";

import "./admin.css";

type Auth = "checking" | "need" | "ok";
type LoginNotice = { text: string; ok: boolean } | null;

function takeResetToken(): string | null {
  const raw = /^#reset=(.+)$/.exec(location.hash)?.[1];
  if (!raw) return null;
  // Сразу убираем из адреса: токен не должен остаться в истории браузера.
  history.replaceState(null, "", location.pathname);
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

export default function AdminPage() {
  const [auth, setAuth] = useState<Auth>("checking");
  const [me, setMe] = useState<AdminMe | null>(null);
  /** Сессия кончилась посреди работы: вход показываем поверх, панель с набранным не трогаем. */
  const [expired, setExpired] = useState(false);
  const [loginNotice, setLoginNotice] = useState<LoginNotice>(null);
  const [resetToken, setResetToken] = useState<string | null>(null);
  const [route, setRoute] = useState<Route>(() => parseRoute(""));

  const loadMe = useCallback(async () => {
    setMe(await adminFetch<AdminMe>("/me"));
    setAuth("ok");
  }, []);

  // Отказ на самом экране входа тоже приходит как 401, но там уже есть своё сообщение:
  // на вход возвращаем только из рабочей панели.
  const authRef = useRef(auth);
  const focusBefore = useRef<HTMLElement | null>(null);
  useEffect(() => {
    authRef.current = auth;
  }, [auth]);

  useEffect(
    () =>
      onSessionExpired(() => {
        if (authRef.current !== "ok") return;
        // Второй отказ подряд приходит уже при открытом входе: прежнее место не затираем.
        focusBefore.current ??= document.activeElement as HTMLElement | null;
        setExpired(true);
        setLoginNotice({
          text: "Вход закончился. Войдите ещё раз, продолжите с того же места.",
          ok: false,
        });
      }),
    [],
  );

  // Панель под входом неактивна, фокус с неё слетает: ставим в поле, потом возвращаем.
  useEffect(() => {
    if (!expired) return;
    document.getElementById("op-login")?.focus();
    return () => {
      const before = focusBefore.current;
      before?.focus();
      // Нажатая кнопка окна могла выключиться: тогда в само окно.
      if (document.activeElement !== before) {
        document.querySelector<HTMLElement>('[role="dialog"] button:not(:disabled)')?.focus();
      }
      focusBefore.current = null;
    };
  }, [expired]);

  async function signInAgain() {
    const next = await adminFetch<AdminMe>("/me");
    // Вошёл другой человек: чужие черновики ему не показываем.
    if (next.operator_id !== me?.operator_id) {
      location.reload();
      return;
    }
    setMe(next);
    setExpired(false);
    retryFailed();
  }

  // Ссылка из бота (`?token=`) меняется на сессию и пропадает из адреса.
  useEffect(() => {
    async function init() {
      const token = new URLSearchParams(location.search).get("token");
      if (token) history.replaceState(null, "", location.pathname + location.hash);
      try {
        if (token) await adminSend("POST", "/authenticate", { token });
        await loadMe();
      } catch (error) {
        setAuth("need");
        if (token) {
          setLoginNotice({
            text: "Ссылка устарела или уже использована. Войдите по паролю или запросите новую в боте: /admin.",
            ok: false,
          });
        } else if (!(error instanceof ApiError && error.status === 401)) {
          setLoginNotice({
            text: "Не получилось связаться с сервером. Обновите страницу через минуту.",
            ok: false,
          });
        }
      }
    }
    void init();
  }, [loadMe]);

  // Адрес доступен только в браузере, поэтому читаем его после монтирования.
  useEffect(() => {
    const applyHash = () => {
      const token = takeResetToken();
      if (token) setResetToken(token);
      // Якоря внутри страницы раздел не меняют.
      if (!location.hash || location.hash.startsWith("#/")) setRoute(parseRoute(location.hash));
    };
    applyHash();
    window.addEventListener("hashchange", applyHash);
    return () => window.removeEventListener("hashchange", applyHash);
  }, []);

  async function logout() {
    try {
      await adminSend("POST", "/logout");
    } catch {
      // Сервер не ответил, но со страницы уводим всё равно.
    }
    location.href = "/admin.html";
  }

  if (resetToken) {
    return (
      <ResetPassword
        token={resetToken}
        onCancel={() => setResetToken(null)}
        onDone={() => {
          setResetToken(null);
          setMe(null);
          setExpired(false);
          setAuth("need");
          setLoginNotice({ text: "Пароль сохранён. Войдите с ним.", ok: true });
        }}
      />
    );
  }

  if (auth !== "ok" || !me) return <LoginScreen notice={loginNotice} onLoggedIn={loadMe} />;

  const { page, filter } = route;
  const pageKey = "id" in page ? `${page.name}-${page.id}` : page.name;

  return (
    <>
      {expired ? (
        <div className="adm-relogin">
          <LoginScreen notice={loginNotice} onLoggedIn={signInAgain} />
        </div>
      ) : null}
      <div inert={expired}>
        <AdminShell active={route.screen} pageKey={pageKey} onLogout={() => void logout()}>
          {page.name === "overview" ? <OverviewScreen /> : null}
          {page.name === "clients" ? <ClientsScreen filter={filter} /> : null}
          {page.name === "client" ? (
            <ClientScreen key={page.id} id={page.id} tab={page.tab} />
          ) : null}
          {page.name === "briefs" ? <BriefsScreen filter={filter} /> : null}
          {page.name === "launch" ? (
            <LaunchScreen
              key={page.id}
              id={page.id}
              materialId={Number(filter.get("material")) || null}
            />
          ) : null}
          {page.name === "campaigns" ? <CampaignsScreen filter={filter} /> : null}
          {page.name === "campaign" ? <CampaignScreen key={page.id} id={page.id} /> : null}
          {page.name === "analytics" ? <AnalyticsScreen filter={filter} /> : null}
          {page.name === "settings" ? (
            <SettingsScreen tab={page.tab} me={me} onMeChange={loadMe} />
          ) : null}
          {page.name === "help" ? <HelpScreen topic={filter.get("topic")} /> : null}
          {expired ? null : (
            <TourHost
              tours={PANEL_TOURS}
              screen={page.name}
              home={{ screen: "overview", hash: routeHash.overview() }}
              scope="admin"
              userId={me.operator_id}
              seen={me.tours_seen}
              helpHref={`${routeHash.help()}?topic=${route.screen}`}
            />
          )}
        </AdminShell>
      </div>
    </>
  );
}
