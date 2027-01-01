"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  apiFetch,
  bankDetailsFieldErrors,
  getBankDetails,
  saveBankDetails,
  type BankDetailsOut,
} from "@/lib/api";

import "./cabinet.css";

/**
 * Четыре шага пути брифа. Порядок значим: по нему строится дорожка статуса.
 * Подписи человеческие — клиент не обязан знать внутренние названия.
 */
const STAGES = [
  { key: "received", title: "Анкета получена", desc: "Мы приняли ваши ответы." },
  {
    key: "parsed",
    title: "Настраиваем рекламу",
    desc: "Переносим ваши ответы в настройки.",
  },
  {
    key: "prepared",
    title: "Готово к запуску",
    desc: "Реклама проходит последнюю проверку перед запуском.",
  },
  { key: "launched", title: "Реклама идёт", desc: "Реклама показывается людям." },
] as const;

/** Показы остановлены: «Реклама идёт» было бы неправдой, поэтому последний шаг другой. */
const STOPPED_STAGE = {
  key: "stopped",
  title: "Реклама остановлена",
  desc: "Сейчас реклама не показывается.",
} as const;

const VARIANT_RU: Record<string, string> = {
  individual: "Частное лицо",
  community: "Бизнес",
};

type BriefStatus = { id: number; variant: string; status: string };

/**
 * Одна кампания клиента в мини-отчёте («Как идёт реклама»). Расхода здесь нет
 * и не будет — сознательное решение проекта, клиент платит за услугу, а не за
 * медиабюджет, закупочную цену видеть не должен.
 */
type ClientCampaignItem = {
  external_id: string;
  goal: string;
  status: string;
  shows: number;
  clicks: number;
  results: number;
  ctr: number;
};

type ClientReportView = { campaigns: ClientCampaignItem[] };

type CabinetView = {
  client_id: number;
  full_name: string | null;
  email: string | null;
  phone: string | null;
  telegram: string | null;
  password_set: boolean;
  briefs: BriefStatus[];
  referral_url: string | null;
  report: ClientReportView;
};

/** Вход — через модалку на главной; неавторизованных отправляем на неё. */
function redirectToLogin() {
  location.href = "/?login=1";
}

/** Первое имя из ФИО: «Здравствуйте, Мария» теплее, чем полное ФИО. */
function firstName(fullName: string | null): string | null {
  if (!fullName) return null;
  const parts = fullName.trim().split(/\s+/);
  return parts.length >= 2 ? parts[1] : parts[0];
}

function StatusTrack({ status }: { status: string }) {
  const stages = status === STOPPED_STAGE.key ? [...STAGES.slice(0, -1), STOPPED_STAGE] : STAGES;
  const currentIndex = stages.findIndex((stage) => stage.key === status);
  return (
    <ol className="track">
      {stages.map((stage, index) => {
        const state =
          currentIndex < 0 || index > currentIndex
            ? "is-todo"
            : index === currentIndex
              ? "is-current"
              : "is-done";
        return (
          <li className={`track__step ${state}`} key={stage.key}>
            <span className="track__dot" aria-hidden="true">
              {index + 1}
            </span>
            <div>
              <div className="track__title">{stage.title}</div>
              <p className="track__desc">{stage.desc}</p>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

/** Значок статуса кампании: подсветка только у явно хороших/плохих исходов. */
function statusBadgeClass(status: string): string {
  if (status === "запущена") return "badge badge--accent";
  if (status === "ошибка запуска") return "badge badge--danger";
  return "badge";
}

/** Целые числа показов/кликов/результатов — с разрядными пробелами, как принято в ru-RU. */
function formatCount(value: number): string {
  return Math.round(value).toLocaleString("ru-RU");
}

function ReportBlock({ report }: { report: ClientReportView }) {
  return (
    <section className="cab-card" aria-labelledby="report-title">
      <h2 id="report-title">Как идёт реклама</h2>
      {report.campaigns.length > 0 ? (
        report.campaigns.map((campaign) => (
          <div className="cab-report__item" key={campaign.external_id}>
            <div className="cab-report__head">
              <span className="cab-report__goal">{campaign.goal}</span>
              <span className={statusBadgeClass(campaign.status)}>{campaign.status}</span>
            </div>
            <dl className="cab-metrics">
              <div className="cab-metric">
                <dt>Показы</dt>
                <dd>{formatCount(campaign.shows)}</dd>
              </div>
              <div className="cab-metric">
                <dt>Клики</dt>
                <dd>{formatCount(campaign.clicks)}</dd>
              </div>
              <div className="cab-metric">
                <dt>Результаты</dt>
                <dd>{formatCount(campaign.results)}</dd>
              </div>
              <div className="cab-metric">
                <dt>CTR</dt>
                <dd>{campaign.ctr.toFixed(2)}%</dd>
              </div>
            </dl>
          </div>
        ))
      ) : (
        <p className="cab-card__sub">
          Реклама ещё не запущена — здесь появятся показы и результаты.
        </p>
      )}
    </section>
  );
}

function ReferralBlock({ url }: { url: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
    } catch {
      // Буфер может быть недоступен — ссылка остаётся видимой и выделяемой.
      return;
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }

  return (
    <section className="cab-card" aria-labelledby="ref-title">
      <h2 id="ref-title">Пригласите клиента — получите скидку</h2>
      <p className="cab-card__sub">
        Отправьте эту ссылку знакомому. Когда он заполнит анкету, мы это увидим и учтём скидку.
      </p>
      <div className="cab-copy">
        <input
          id="referral-url"
          name="referral_url"
          className="cab-copy__field"
          value={url}
          readOnly
          aria-label="Ваша реферальная ссылка"
        />
        <button className="btn btn--primary" type="button" onClick={() => void copy()}>
          {copied ? "Скопировано" : "Скопировать"}
        </button>
      </div>
      <p className="cab-copy__status" role="status">
        {copied ? "Ссылка скопирована в буфер обмена." : ""}
      </p>
    </section>
  );
}

/** Человеческий текст кода ошибки поля реквизитов (`services/bank_details.py`, spec §E). */
const BANK_DETAILS_ERROR_RU: Record<string, string> = {
  required: "Заполните это поле.",
  too_long: "Слишком длинное значение — не больше 255 символов.",
  bik_format: "БИК — 9 цифр.",
  account_format: "Расчётный счёт — 20 цифр.",
  account_checksum: "Счёт не сходится с БИК — проверьте цифры.",
  corr_format: "Корр. счёт — 20 цифр, начинается с 30101.",
  corr_checksum: "Корр. счёт не сходится с БИК — проверьте цифры.",
};

const EMPTY_BANK_DETAILS: BankDetailsOut = {
  payer_name: "",
  bank_name: "",
  bik: "",
  settlement_account: "",
  correspondent_account: "",
};

const BANK_DETAILS_FIELDS: {
  key: keyof BankDetailsOut;
  label: string;
  numeric?: boolean;
  maxLength?: number;
}[] = [
  { key: "payer_name", label: "Наименование плательщика" },
  { key: "bank_name", label: "Банк" },
  { key: "bik", label: "БИК", numeric: true, maxLength: 9 },
  { key: "settlement_account", label: "Расчётный счёт", numeric: true, maxLength: 20 },
  { key: "correspondent_account", label: "Корр. счёт", numeric: true, maxLength: 20 },
];

/**
 * Раздел «Реквизиты для документов» (spec 2026-09-19 §E). Своя загрузка и
 * сохранение — отдельный эндпоинт от основного `GET /cabinet`. `token` нужен,
 * когда клиент открыл кабинет по ссылке входа без cookie-сессии (пароль уже
 * установлен, `CabinetPage` тогда не выдаёт cookie, см. `getBankDetails`).
 */
function BankDetailsBlock({ token }: { token: string | null }) {
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [form, setForm] = useState<BankDetailsOut>(EMPTY_BANK_DETAILS);
  const [hint, setHint] = useState<string | null>(null);
  const [hasSaved, setHasSaved] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [saveError, setSaveError] = useState("");

  useEffect(() => {
    let cancelled = false;
    getBankDetails(token)
      .then((data) => {
        if (cancelled) return;
        if (data.bank_details) {
          setForm(data.bank_details);
          setHasSaved(true);
        } else {
          setHint(data.brief_hint);
        }
        setStatus("ready");
      })
      .catch(() => {
        if (!cancelled) setStatus("error");
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  function updateField(field: keyof BankDetailsOut, value: string) {
    setForm((prev) => ({ ...prev, [field]: value }));
    setSaved(false);
    setFieldErrors((prev) => {
      if (!(field in prev)) return prev;
      const next = { ...prev };
      delete next[field];
      return next;
    });
  }

  async function handleSave() {
    setSaveError("");
    setFieldErrors({});
    setSaving(true);
    try {
      const result = await saveBankDetails(form, token);
      setForm(result.bank_details);
      setHasSaved(true);
      setSaved(true);
    } catch (err) {
      const errors = bankDetailsFieldErrors(err);
      if (errors) {
        setFieldErrors(errors);
      } else {
        setSaveError("Не удалось сохранить реквизиты. Попробуйте позже.");
      }
    }
    setSaving(false);
  }

  return (
    <section className="cab-card" aria-labelledby="bank-title">
      <h2 id="bank-title">Реквизиты для документов</h2>
      <p className="cab-card__sub">
        Нужны для оформления документов по услуге. Автоматически никуда не переносим.
      </p>

      {status === "loading" ? <p className="cab-card__sub">Загружаем…</p> : null}

      {status === "error" ? (
        <p className="cab-card__sub">Не удалось загрузить реквизиты. Обновите страницу.</p>
      ) : null}

      {status === "ready" ? (
        <>
          {!hasSaved && hint ? <p className="cab-bank-hint">В анкете вы указали: {hint}</p> : null}

          {BANK_DETAILS_FIELDS.map((field) => (
            <div className="form-field" key={field.key}>
              <label htmlFor={`bank-${field.key}`}>{field.label}</label>
              <input
                id={`bank-${field.key}`}
                name={field.key}
                type="text"
                inputMode={field.numeric ? "numeric" : undefined}
                maxLength={field.maxLength}
                value={form[field.key]}
                onChange={(event) => updateField(field.key, event.target.value)}
              />
              {fieldErrors[field.key] ? (
                <p className="cab-field-error" role="alert">
                  {BANK_DETAILS_ERROR_RU[fieldErrors[field.key]] ?? "Проверьте значение."}
                </p>
              ) : null}
            </div>
          ))}

          <button
            className="btn btn--primary"
            type="button"
            disabled={saving}
            onClick={() => void handleSave()}
          >
            {saving ? "Сохраняем…" : "Сохранить"}
          </button>

          {saved ? (
            <p className="cab-bank-success" role="status">
              Реквизиты сохранены.
            </p>
          ) : null}

          {saveError ? (
            <div className="result err show" role="alert">
              {saveError}
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

export default function CabinetPage() {
  const [view, setView] = useState<CabinetView | null>(null);
  const [needPassword, setNeedPassword] = useState(false);
  const [error, setError] = useState("");
  const [setpwError, setSetpwError] = useState("");
  const [pw1, setPw1] = useState("");
  const [pw2, setPw2] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [email, setEmail] = useState<string | null>(null);
  // Заполняется только при входе по ссылке без cookie-сессии (пароль уже
  // установлен) — реквизитам нужен тот же токен, что и основному GET /cabinet.
  const [authToken, setAuthToken] = useState<string | null>(null);

  /** Загрузить кабинет по session-cookie (без токена в URL). */
  const loadCabinet = useCallback(async () => {
    try {
      const data = await apiFetch<CabinetView>("/cabinet");
      setView(data);
      setNeedPassword(false);
      return true;
    } catch {
      return false;
    }
  }, []);

  useEffect(() => {
    async function init() {
      const token = new URLSearchParams(location.search).get("token");

      if (token) {
        try {
          const data = await apiFetch<CabinetView>(`/cabinet?token=${encodeURIComponent(token)}`);
          if (!data.password_set) {
            // Первый вход — обязательная установка пароля.
            setView(null);
            setEmail(data.email);
            setNeedPassword(true);
          } else {
            setView(data);
            // Токен-вход не выдаёт cookie (её ставят только /login и
            // /set-password) — без него запросы реквизитов получили бы 401.
            setAuthToken(token);
          }
        } catch {
          // Токен недействителен или истёк — на модалку входа.
          redirectToLogin();
        }
        return;
      }

      if (!(await loadCabinet())) {
        redirectToLogin();
      }
    }

    void init();
  }, [loadCabinet]);

  async function handleSetPassword() {
    setSetpwError("");

    if (pw1.length < 8) {
      setSetpwError("Пароль должен быть не короче 8 символов.");
      return;
    }
    if (pw1 !== pw2) {
      setSetpwError("Пароли не совпадают.");
      return;
    }

    const token = new URLSearchParams(location.search).get("token");
    try {
      await apiFetch("/cabinet/set-password", {
        method: "POST",
        body: JSON.stringify({ token, password: pw1 }),
      });
      // Пароль установлен, cookie-сессия выдана — открываем кабинет.
      if (!(await loadCabinet())) {
        setError("Пароль сохранён. Обновите страницу для входа.");
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setSetpwError("Ссылка недействительна или истекла. Запросите новую.");
      } else {
        setSetpwError("Не удалось сохранить пароль. Попробуйте позже.");
      }
    }
  }

  async function handleLogout() {
    try {
      await apiFetch("/cabinet/logout", { method: "POST" });
    } catch {
      // Разлогин локально важнее, чем ответ сервера.
    }
    location.href = "/";
  }

  const contacts = [
    view?.email ? { label: "Почта", value: view.email } : null,
    view?.phone ? { label: "Телефон", value: view.phone } : null,
    view?.telegram ? { label: "Telegram", value: view.telegram } : null,
  ].filter((line): line is { label: string; value: string } => line !== null);

  const name = firstName(view?.full_name ?? null);

  return (
    <div className="cab">
      <a className="skip-link" href="#cab-main">
        Перейти к содержимому
      </a>

      <header className="cab-header">
        <div className="cab-header__inner">
          <Link className="cab-brand" href="/">
            Ads<span className="cab-brand__dot">·</span>auto
          </Link>
          {view ? (
            <button
              className="btn btn--ghost cab-logout"
              type="button"
              onClick={() => void handleLogout()}
            >
              Выйти
            </button>
          ) : null}
        </div>
      </header>

      <main id="cab-main" className="cab-main">
        {/* Первый вход: установка пароля */}
        {needPassword ? (
          <section className="cab-narrow">
            <span className="eyebrow">Первый вход</span>
            <h1>Задайте пароль</h1>
            <p className="lead">
              По нему вы будете входить в кабинет
              {email ? (
                <>
                  {" "}
                  под адресом <strong>{email}</strong>
                </>
              ) : null}
              . Забудете — пришлём ссылку для входа на почту.
            </p>

            <div className="cab-card">
              <div className="form-field">
                <label htmlFor="pw1">Пароль</label>
                <input
                  id="pw1"
                  type={showPw ? "text" : "password"}
                  autoComplete="new-password"
                  value={pw1}
                  onChange={(event) => setPw1(event.target.value)}
                />
                <p className={pw1.length >= 8 ? "cab-rule is-ok" : "cab-rule"}>
                  {pw1.length >= 8 ? "Длина подходит" : "Не меньше 8 символов"}
                </p>
              </div>

              <div className="form-field">
                <label htmlFor="pw2">Повторите пароль</label>
                <input
                  id="pw2"
                  type={showPw ? "text" : "password"}
                  autoComplete="new-password"
                  value={pw2}
                  onChange={(event) => setPw2(event.target.value)}
                />
                <p className={pw2 && pw1 === pw2 ? "cab-rule is-ok" : "cab-rule"}>
                  {pw2 && pw1 === pw2 ? "Пароли совпадают" : "Введите пароль ещё раз"}
                </p>
              </div>

              <label className="cab-show">
                <input
                  type="checkbox"
                  checked={showPw}
                  onChange={(event) => setShowPw(event.target.checked)}
                />
                Показать пароль
              </label>

              {setpwError ? (
                <div className="result err show" role="alert">
                  {setpwError}
                </div>
              ) : null}

              <button
                className="btn btn--primary cab-submit"
                type="button"
                onClick={() => void handleSetPassword()}
              >
                Сохранить и войти
              </button>
            </div>
          </section>
        ) : null}

        {/* Кабинет */}
        {view ? (
          <section className="cab-narrow">
            <span className="eyebrow">Личный кабинет</span>
            <h1>{name ? `Здравствуйте, ${name}` : "Здравствуйте"}</h1>
            <p className="lead">
              Здесь ваши анкеты и то, как идёт реклама. Расход не показываем — только результат.
            </p>

            {view.briefs.length > 0 ? (
              view.briefs.map((brief) => (
                <section className="cab-card" key={brief.id} aria-labelledby={`brief-${brief.id}`}>
                  <div className="cab-card__head">
                    <h2 id={`brief-${brief.id}`}>
                      Анкета <span className="cab-mono">№{brief.id}</span>
                    </h2>
                    <span className="badge">{VARIANT_RU[brief.variant] ?? brief.variant}</span>
                  </div>
                  <StatusTrack status={brief.status} />
                </section>
              ))
            ) : (
              <section className="cab-card cab-empty">
                <h2>Анкет пока нет</h2>
                <p>Как только вы заполните анкету, она появится здесь.</p>
                <a className="btn btn--primary" href="/brief-individual.html">
                  Заполнить анкету
                </a>
              </section>
            )}

            <ReportBlock report={view.report} />

            {view.referral_url ? <ReferralBlock url={view.referral_url} /> : null}

            <BankDetailsBlock token={authToken} />

            <section className="cab-card" aria-labelledby="profile-title">
              <h2 id="profile-title">Ваши контакты</h2>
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
            </section>
          </section>
        ) : null}

        {error ? (
          <div className="cab-narrow">
            <div className="result err show" role="alert">
              {error}
            </div>
          </div>
        ) : null}
      </main>
    </div>
  );
}
