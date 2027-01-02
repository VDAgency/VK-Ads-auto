"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { Segmented } from "@/components/admin/ui/Segmented";
import { ApiError, apiFetch } from "@/lib/api";
import { forgetLinkToken } from "@/lib/linkToken";

/** Клиент: пароль или ссылка на почту. Администратор: вход и письмо о новом пароле. */
type LoginMode = "pw" | "link" | "admin" | "admin-reset";

const FIRST_FIELD: Record<LoginMode, string> = {
  pw: "lm-email",
  link: "lm-forgot-email",
  admin: "lm-admin-login",
  "admin-reset": "lm-admin-email",
};

const NO_CONNECTION = "Не удалось связаться с сервером. Проверьте соединение.";
const TOO_MANY = "Слишком много попыток. Подождите немного и попробуйте снова.";

/** Раздел, из которого отправили на вход: `/?login=1#account`. */
function returnHash(): string {
  return new URLSearchParams(location.search).has("login") ? location.hash : "";
}

/** Поле пароля с кнопкой «показать». */
function PasswordInput({ id }: { id: string }) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="lp-input-wrap">
      <input
        id={id}
        name="password"
        type={visible ? "text" : "password"}
        autoComplete="current-password"
        placeholder="Ваш пароль"
        required
      />
      <button
        className={visible ? "lp-eye is-on" : "lp-eye"}
        type="button"
        aria-label={visible ? "Скрыть пароль" : "Показать пароль"}
        aria-pressed={visible}
        data-toggle-password={id}
        onClick={() => setVisible((value) => !value)}
      >
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <path
            d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z"
            stroke="currentColor"
            strokeWidth="1.8"
          />
          <circle cx="12" cy="12" r="3" stroke="currentColor" strokeWidth="1.8" />
        </svg>
      </button>
    </div>
  );
}

/**
 * Окно входа. Сначала форма клиента, вход для администратора по ссылке внизу.
 *
 * Перенос прежнего инлайнового скрипта лендинга без потерь по доступности
 * (WAI-ARIA APG): ловушка фокуса внутри карточки, Esc закрывает и возвращает
 * фокус на элемент-открыватель, `aria-modal` + `aria-labelledby`, submit по
 * Enter, `aria-pressed` на сегментном переключателе и на кнопке показа пароля.
 *
 * Открывается кликом по любому элементу с `data-open-login` (они разбросаны по
 * странице: шапка, герой, финальный CTA) и автоматически при `?login=1` —
 * туда отправляет личный кабинет, если сессии нет. `?login=connect` — вход понадобился
 * посреди подключения рекламного кабинета, `?login=link` — ссылка из письма не подошла.
 */
export function LoginModal() {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<LoginMode>("pw");
  const [error, setError] = useState("");
  const [loggingIn, setLoggingIn] = useState(false);
  const [sendingLink, setSendingLink] = useState(false);
  const [reason, setReason] = useState<string | null>(null);
  const [linkMsg, setLinkMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const cardRef = useRef<HTMLDivElement>(null);
  const lastFocusedRef = useRef<HTMLElement | null>(null);

  const openModal = useCallback(() => {
    lastFocusedRef.current = document.activeElement as HTMLElement | null;
    setError("");
    setLinkMsg(null);
    setMode("pw");
    setOpen(true);
  }, []);

  const closeModal = useCallback(() => {
    setOpen(false);
    lastFocusedRef.current?.focus?.();
  }, []);

  // Открыватели раскиданы по статической разметке страницы — вешаемся на них
  // так же, как прежний скрипт: по атрибуту, а не по конкретным id.
  useEffect(() => {
    const openers = Array.from(document.querySelectorAll<HTMLElement>("[data-open-login]"));
    const onClick = (event: Event) => {
      event.preventDefault();
      openModal();
    };
    openers.forEach((el) => el.addEventListener("click", onClick));
    return () => openers.forEach((el) => el.removeEventListener("click", onClick));
  }, [openModal]);

  // Открыть сразу по ?login=1 (редирект из кабинета без сессии).
  // Эффект здесь неизбежен: страница пререндерится статически, и начальное
  // состояние на сервере обязано быть «закрыто» — иначе разъедется гидратация.
  // Прочитать location можно только после монтирования, отсюда одно-разовый
  // setState на старте.
  useEffect(() => {
    const asked = new URLSearchParams(location.search).get("login");
    if (asked === "1" || asked === "connect" || asked === "link") {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      openModal();
      setReason(asked);
    }
  }, [openModal]);

  // Блокировка прокрутки фона + Esc.
  useEffect(() => {
    if (!open) return;

    document.body.style.overflow = "hidden";
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") closeModal();
    };
    document.addEventListener("keydown", onKeyDown);

    return () => {
      document.body.style.overflow = "";
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open, closeModal]);

  // Фокус на первое поле выбранного способа входа.
  useEffect(() => {
    if (!open) return;
    const timer = setTimeout(() => document.getElementById(FIRST_FIELD[mode])?.focus(), 20);
    return () => clearTimeout(timer);
  }, [open, mode]);

  /** Ловушка фокуса: Tab ходит по кругу внутри карточки, не уходя на фон. */
  function handleCardKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.key !== "Tab" || !cardRef.current) return;

    const focusable = Array.from(
      cardRef.current.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input:not([disabled]), select, textarea, [tabindex]:not([tabindex="-1"])',
      ),
      // Скрытая панель (второй способ входа) в обход не участвует.
    ).filter((el) => el.offsetParent !== null);

    if (!focusable.length) return;

    const first = focusable[0];
    const last = focusable[focusable.length - 1];

    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function switchMode(next: LoginMode) {
    setMode(next);
    setError("");
    setLinkMsg(null);
  }

  const isAdmin = mode === "admin" || mode === "admin-reset";

  async function handlePasswordSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (loggingIn) return;
    setError("");

    const form = new FormData(event.currentTarget);
    const login = String(form.get("login") ?? "").trim();
    const password = String(form.get("password") ?? "");

    if (!login || !password) {
      setError(isAdmin ? "Введите почту или Telegram ID и пароль." : "Введите почту и пароль.");
      return;
    }

    setLoggingIn(true);
    try {
      if (isAdmin) {
        await apiFetch("/admin/login", {
          method: "POST",
          body: JSON.stringify({ login, password }),
        });
        location.href = "/admin.html";
      } else {
        await apiFetch("/cabinet/login", {
          method: "POST",
          body: JSON.stringify({ email: login, password }),
        });
        forgetLinkToken();
        location.href = `/cabinet.html${returnHash()}`;
      }
      return;
    } catch (err) {
      if (!(err instanceof ApiError)) setError(NO_CONNECTION);
      else if (err.status === 429) setError(TOO_MANY);
      else if (err.status === 401) {
        setError(isAdmin ? "Логин или пароль не подходят." : "Неверная почта или пароль.");
      } else if (err.status === 403) setError("Личный кабинет закрыт, напишите специалисту.");
      else setError("Войти не получилось. Попробуйте чуть позже.");
    }
    setLoggingIn(false);
  }

  async function handleLinkSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (sendingLink) return;

    const email = String(new FormData(event.currentTarget).get("email") ?? "").trim();
    setLinkMsg(null);
    if (!email) {
      setLinkMsg({ ok: false, text: "Введите почту." });
      return;
    }

    setSendingLink(true);
    try {
      await apiFetch(isAdmin ? "/admin/request-link" : "/cabinet/request-link", {
        method: "POST",
        body: JSON.stringify({ email }),
      });
      // Ответ намеренно не раскрывает, есть ли такой человек.
      setLinkMsg({
        ok: true,
        text: isAdmin
          ? "Если такой администратор есть, мы отправили письмо со ссылкой для нового пароля."
          : "Если вы уже заполняли анкету с этой почтой, ссылка для входа придёт письмом. Шлём не чаще раза в 10 минут: проверьте прошлое письмо и папку «Спам».",
      });
    } catch (err) {
      setLinkMsg({
        ok: false,
        text: err instanceof ApiError && err.status === 429 ? TOO_MANY : NO_CONNECTION,
      });
    }
    setSendingLink(false);
  }

  const passwordSubmit = (
    <>
      <div className="lp-modal__error" role="alert" hidden={!error}>
        {error}
      </div>
      <button
        className={
          loggingIn
            ? "btn btn--primary lp-modal__submit is-loading"
            : "btn btn--primary lp-modal__submit"
        }
        type="submit"
        disabled={loggingIn}
      >
        {loggingIn ? "Входим…" : "Войти"}
      </button>
    </>
  );

  const linkSubmit = (
    <>
      <div
        className={linkMsg ? `lp-modal__msg ${linkMsg.ok ? "is-ok" : "is-err"}` : "lp-modal__msg"}
        role="status"
        hidden={!linkMsg}
      >
        {linkMsg?.text}
      </div>
      <button
        className={sendingLink ? "btn lp-modal__submit is-loading" : "btn lp-modal__submit"}
        type="submit"
        disabled={sendingLink}
      >
        {sendingLink ? "Отправляем…" : "Прислать ссылку"}
      </button>
    </>
  );

  return (
    <div
      className="lp-modal"
      id="login-modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="lm-title"
      aria-describedby="lm-sub"
      hidden={!open}
    >
      <div className="lp-modal__backdrop" onClick={closeModal}></div>

      <div className="lp-modal__card" ref={cardRef} onKeyDown={handleCardKeyDown}>
        <button
          className="lp-modal__close"
          type="button"
          aria-label="Закрыть окно"
          onClick={closeModal}
        >
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path
              d="M6 6l12 12M18 6 6 18"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
            />
          </svg>
        </button>

        <div className="lp-modal__head">
          <span className="lp-modal__badge" aria-hidden="true">
            A
          </span>
          <h2 className="lp-modal__title" id="lm-title">
            {isAdmin ? "Вход для администратора" : "Вход в личный кабинет"}
          </h2>
          <p className="lp-modal__sub" id="lm-sub">
            {isAdmin
              ? "Панель управления рекламой и клиентами."
              : reason === "connect"
                ? "Войдите, чтобы закончить подключение рекламного кабинета."
                : reason === "link"
                  ? "Ссылка из письма не подошла: она устарела или её уже использовали. Войдите по паролю или запросите новую ссылку."
                  : "Как идёт ваша реклама, в одном месте."}
          </p>
        </div>

        {isAdmin ? null : (
          <Segmented
            value={mode}
            onChange={switchMode}
            ariaLabel="Способ входа"
            options={[
              { value: "pw", label: "По паролю" },
              { value: "link", label: "По ссылке на почту" },
            ]}
          />
        )}

        {mode === "pw" ? (
          <form className="lp-modal__pane" key="pw" noValidate onSubmit={handlePasswordSubmit}>
            <div className="form-field">
              <label htmlFor="lm-email">Почта</label>
              <input
                id="lm-email"
                name="login"
                type="email"
                autoComplete="email"
                placeholder="you@example.com"
                required
              />
            </div>
            <div className="form-field">
              <label htmlFor="lm-password">Пароль</label>
              <PasswordInput id="lm-password" />
            </div>
            {passwordSubmit}
          </form>
        ) : null}

        {/* Ссылка на почту: первый вход или забытый пароль. */}
        {mode === "link" ? (
          <form className="lp-modal__pane" key="link" noValidate onSubmit={handleLinkSubmit}>
            <p className="lp-modal__hint">
              Пришлём ссылку для входа. Подойдёт, если вы ещё не задавали пароль или забыли его.
            </p>
            <div className="form-field">
              <label htmlFor="lm-forgot-email">Почта</label>
              <input
                id="lm-forgot-email"
                name="email"
                type="email"
                autoComplete="email"
                placeholder="you@example.com"
                required
              />
            </div>
            {linkSubmit}
          </form>
        ) : null}

        {mode === "admin" ? (
          <form className="lp-modal__pane" key="admin" noValidate onSubmit={handlePasswordSubmit}>
            <div className="form-field">
              <label htmlFor="lm-admin-login">Почта или Telegram ID</label>
              <input
                id="lm-admin-login"
                name="login"
                type="text"
                autoComplete="username"
                autoCapitalize="off"
                required
              />
            </div>
            <div className="form-field">
              <label htmlFor="lm-admin-password">Пароль</label>
              <PasswordInput id="lm-admin-password" />
            </div>
            {passwordSubmit}
            <button
              className="lp-modal__link"
              type="button"
              onClick={() => switchMode("admin-reset")}
            >
              Забыли пароль?
            </button>
          </form>
        ) : null}

        {mode === "admin-reset" ? (
          <form className="lp-modal__pane" key="reset" noValidate onSubmit={handleLinkSubmit}>
            <p className="lp-modal__hint">
              Пришлём письмо со ссылкой, по ней зададите новый пароль.
            </p>
            <div className="form-field">
              <label htmlFor="lm-admin-email">Почта администратора</label>
              <input id="lm-admin-email" name="email" type="email" autoComplete="email" required />
            </div>
            {linkSubmit}
            <button className="lp-modal__link" type="button" onClick={() => switchMode("admin")}>
              Вернуться ко входу
            </button>
          </form>
        ) : null}

        <div className="lp-modal__foot">
          {isAdmin ? (
            <button className="lp-modal__link" type="button" onClick={() => switchMode("pw")}>
              Вход для клиентов
            </button>
          ) : (
            <>
              <p>
                Ещё не заполняли анкету? <a href="/brief-individual.html">Заполнить анкету</a>
              </p>
              <button className="lp-modal__link" type="button" onClick={() => switchMode("admin")}>
                Вход для администратора
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
