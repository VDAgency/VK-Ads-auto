"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { FilePicker } from "@/components/client/FilePicker";
import { UploadList } from "@/components/client/UploadList";
import "@/components/client/uploads.css";
import {
  ApiError,
  apiFetch,
  uploadFile,
  withToken,
  type BriefAccepted,
  type CabinetView,
  type UploadOptions,
} from "@/lib/api";
import { draftKey, readDraft } from "@/lib/briefDraft";
import { forgetLinkToken, linkToken, takeLinkToken } from "@/lib/linkToken";
import { goToLogin } from "@/lib/login";
import { MAX_BRIEF_FILES } from "@/lib/materialFiles";
import { currentRefCode, forgetRefCode } from "@/lib/referral";
import { useUploads, type Uploads } from "@/lib/useUploads";

import { BriefFormDone, type BriefOutcome } from "./BriefFormDone";

import { BriefGoalSurface } from "./BriefGoalSurface";

/** Вариант брифа: определяет и набор полей, и то, что уходит в ядро. */
export type BriefVariant = "individual" | "community";

/** Вариант выбора в карточках или выпадающем списке. */
export type BriefChoice = {
  /** Значение, уходящее в payload. Разбирается `services/brief_parser.py`. */
  value: string;
  label: string;
  /** Недоступный вариант: рендерится заблокированным с пометкой «скоро». */
  disabled?: boolean;
};

type FieldBase = {
  /** Ключ payload; должен совпадать с ключом в `services/brief_fields.py`. */
  name: string;
  label: string;
  hint?: string;
  required?: boolean;
  /** Текст под полем, когда оно осталось незаполненным. */
  error?: string;
  /** Ограничение длины: без него в поле уходит текст любого размера. */
  maxLength?: number;
  /** Допустимый вид значения (атрибут pattern). */
  pattern?: string;
};

export type BriefField =
  | (FieldBase & {
      kind: "input";
      type?: "text" | "email" | "tel" | "url";
      placeholder?: string;
      autoComplete?: string;
      inputMode?: "numeric" | "tel";
      link?: { href: string; text: string };
    })
  | (FieldBase & { kind: "textarea"; placeholder?: string; rows?: number })
  | (FieldBase & { kind: "select"; placeholder?: string; options: BriefChoice[] })
  | (FieldBase & { kind: "choices"; options: BriefChoice[] })
  // Возраст — одна строка формы, но два поля payload: age_from и age_to.
  | { kind: "age"; label: string; hint?: string };

export type BriefRow =
  | { kind: "section"; num: number; title: string }
  // Пара полей в одну строку на десктопе, друг под другом на мобильном.
  | { kind: "pair"; items: [BriefField, BriefField] }
  | { kind: "instruction"; title: string; steps: ReactNode[] }
  | { kind: "notice"; text: string }
  // Цель рекламы (вкладки) + площадка внутри неё + ссылка на объект — один
  // блок, а не три независимых поля: подсказка «ссылки на объект» зависит от
  // выбранной цели, поэтому все три живут в общем состоянии (`BriefGoalSurface`).
  // `includeGoalField` — только у брифа бизнеса есть отдельное поле `goal`
  // (`services/brief_fields.py`); у физлица его в канонической карте нет,
  // добавлять новое поле нельзя — сдвинет нумерацию правок `номер.значение`.
  | { kind: "goal-surface"; includeGoalField: boolean }
  // Фото и видео. Выбираются вместе с ответами, отправляются после приёма анкеты.
  | { kind: "files" }
  | BriefField;

type BriefFormProps = {
  variant: BriefVariant;
  rows: BriefRow[];
  /** Чат специалиста; `null` — контакт не задан при сборке. */
  contactUrl: string | null;
  /** Подпись под кнопкой отправки. */
  footer?: ReactNode;
};

type ResultKind = "ok" | "err";

/** Строки без полей: в ответах анкеты их нет. */
function isDecor(
  row: BriefRow,
): row is Extract<BriefRow, { kind: "section" | "instruction" | "notice" | "files" }> {
  return ["section", "instruction", "notice", "files"].includes(row.kind);
}

/** Сколько цифр бывает в ИНН, ОГРН и ОГРНИП (`services/clients.py`). */
const TAX_ID_LENGTHS = [10, 12, 13, 15];

/** Поля, которые заполнены, но так не подойдут: имя поля → что исправить. */
function wrongFormat(payload: Record<string, string>): Record<string, string> {
  const errors: Record<string, string> = {};
  if (payload.email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(payload.email)) {
    errors.email = "Проверьте адрес: он должен быть вида name@mail.ru";
  }
  const taxId = payload.tax_id?.replace(/\s/g, "") ?? "";
  if (taxId && !(/^[0-9]+$/.test(taxId) && TAX_ID_LENGTHS.includes(taxId.length))) {
    errors.tax_id = "Проверьте номер: в ИНН 10 или 12 цифр, в ОГРН 13, в ОГРНИП 15";
  }
  return errors;
}

/** Контакты, которые в повторной анкете уже известны из личного кабинета. */
const KNOWN_CONTACTS = ["full_name", "email", "phone", "telegram"] as const;

/** Поля payload, которыми владеет блок «цель + площадка» (см. `BriefRow.goal-surface`). */
function goalSurfaceFieldNames(row: { includeGoalField: boolean }): string[] {
  return ["target_type", "object_url", ...(row.includeGoalField ? ["goal"] : [])];
}

/** Ключи payload, которые создаёт строка формы. */
function fieldNames(row: BriefRow): string[] {
  if (isDecor(row)) return [];
  if (row.kind === "pair") return row.items.flatMap(fieldNames);
  if (row.kind === "age") return ["age_from", "age_to"];
  if (row.kind === "goal-surface") return goalSurfaceFieldNames(row);
  return [row.name];
}

/** Обязательные поля строки, оставшиеся пустыми. */
function missingNames(row: BriefRow, payload: Record<string, string>): string[] {
  if (isDecor(row)) return [];
  if (row.kind === "pair") return row.items.flatMap((item) => missingNames(item, payload));
  if (row.kind === "age") return [];
  if (row.kind === "goal-surface") {
    // Площадка и ссылка на объект обязательны всегда; поле `goal` —
    // декоративное (сервер выводит цель из target_type,
    // `services/goals.goal_for_target_type`), от него ничего не зависит,
    // поэтому в списке обязательных его нет.
    const missing: string[] = [];
    if (!payload.target_type) missing.push("target_type");
    if (!payload.object_url) missing.push("object_url");
    return missing;
  }
  if (!row.required) return [];
  return payload[row.name] ? [] : [row.name];
}

/** Все незаполненные обязательные поля — в порядке отображения. */
function collectMissing(rows: BriefRow[], payload: Record<string, string>): string[] {
  return rows.flatMap((row) => missingNames(row, payload));
}

/**
 * Форма анкеты. Две работы:
 * - публичная: `?t=` (приглашение) и `?ref=` (рефералка), файлы по `upload_token`;
 * - из личного кабинета (`?from=cabinet`): ещё одна анкета вошедшего клиента.
 *
 * Файлы уходят только после приёма анкеты: до этого им не к чему прикрепиться.
 */
export function BriefForm({ variant, rows, contactUrl, footer }: BriefFormProps) {
  // Имя поля → своя причина; пустая строка — обычный текст поля («Укажите …»).
  const [errors, setErrors] = useState<Readonly<Record<string, string>>>({});
  const [result, setResult] = useState<{ kind: ResultKind; message: ReactNode } | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [outcome, setOutcome] = useState<BriefOutcome | null>(null);
  const resultRef = useRef<HTMLDivElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const uploads = useUploads();
  const sendFile = useRef<((file: File, options: UploadOptions) => Promise<unknown>) | null>(null);

  function showResult(kind: ResultKind, message: ReactNode, scroll = true) {
    setResult({ kind, message });
    if (!scroll) return;
    requestAnimationFrame(() => {
      resultRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    });
  }

  /**
   * Подвести к первому незаполненному полю.
   *
   * Без этого человек, заполнивший 19–29 полей, получал общее сообщение внизу
   * страницы и искал красные рамки прокруткой — на телефоне это около
   * четырёх тысяч пикселей вслепую.
   */
  function focusFirstInvalid(name: string) {
    // `:not(:disabled)` — поля цели/площадки (`BriefGoalSurface`) держат панели
    // всех вкладок смонтированными разом; у неактивных `<fieldset disabled>`
    // (см. компонент), и без исключения фокус мог достаться невидимому полю.
    const el = formRef.current?.querySelector<HTMLElement>(`[name="${name}"]:not(:disabled)`);
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    // Фокус после прокрутки: иначе браузер сам дёрнет вид на своё место.
    window.setTimeout(() => el.focus({ preventScroll: true }), 320);
  }

  /** Сохранить заполненное. Вызывается на каждый ввод и выбор. */
  function saveDraft() {
    const form = formRef.current;
    if (!form) return;
    const data: Record<string, string> = {};
    for (const [name, value] of new FormData(form).entries()) {
      if (typeof value === "string" && value !== "") data[name] = value;
    }
    try {
      window.localStorage.setItem(draftKey(variant), JSON.stringify(data));
    } catch {
      // Приватный режим или переполненное хранилище: черновик не критичен.
    }
  }

  function clearDraft() {
    try {
      window.localStorage.removeItem(draftKey(variant));
    } catch {
      // см. saveDraft
    }
  }

  // Восстановление черновика. Обновление страницы, кнопка «назад» или звонок
  // на телефоне прежде стирали все ответы без предупреждения.
  useEffect(() => {
    const draft = readDraft(variant);
    const form = formRef.current;
    if (!form || Object.keys(draft).length === 0) return;

    // `goal` — не здесь: это скрытое поле, полностью вычисляемое из активной
    // вкладки `BriefGoalSurface` (React-состояние), а не пользовательский
    // ввод — восстанавливать нечего, значение подставится само, как только
    // `BriefGoalSurface` определит вкладку по восстановленному `target_type`.
    // Сам `target_type` из общего восстановления НЕ исключён: панели всех
    // вкладок смонтированы одновременно (`BriefGoalSurface` держит их в DOM
    // через `<fieldset hidden disabled>`, а не монтирует по одной), поэтому
    // этот же цикл находит нужное радио независимо от того, какая вкладка
    // видима на экране в момент восстановления.
    const ownedByGoalSurface = new Set(
      rows.some((row) => row.kind === "goal-surface") ? ["goal"] : [],
    );
    for (const [name, value] of Object.entries(draft)) {
      if (ownedByGoalSurface.has(name)) continue;
      const el = form.elements.namedItem(name);
      if (el instanceof RadioNodeList) {
        for (const node of Array.from(el)) {
          if (node instanceof HTMLInputElement && node.value === value) node.checked = true;
        }
      } else if (
        el instanceof HTMLInputElement ||
        el instanceof HTMLTextAreaElement ||
        el instanceof HTMLSelectElement
      ) {
        el.value = value;
      }
    }
    showResult("ok", "Мы восстановили то, что вы заполняли раньше.", false);
  }, [variant, rows]);

  // Ещё одна анкета из личного кабинета: контакты клиента уже известны.
  const fillContacts = useCallback(async () => {
    const params = new URLSearchParams(location.search);
    if (params.get("from") !== "cabinet") return;
    const link = takeLinkToken();
    try {
      const view = await apiFetch<CabinetView>(withToken("/cabinet", link));
      if (link && !view.link_valid) forgetLinkToken();
      for (const name of KNOWN_CONTACTS) {
        const input = formRef.current?.elements.namedItem(name);
        if (input instanceof HTMLInputElement && !input.value) input.value = view[name] ?? "";
      }
    } catch (error) {
      if (error instanceof ApiError && error.status === 403) setOutcome({ kind: "closed" });
      if (error instanceof ApiError && error.status === 401) {
        forgetLinkToken();
        goToLogin(link ? "link" : "1");
      }
      // Остальное не мешает: контакты можно вписать самому.
    }
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void fillContacts();
  }, [fillContacts]);

  function showErrors(next: Record<string, string>) {
    setErrors(next);
    const first = rows.flatMap(fieldNames).find((name) => name in next);
    if (first) focusFirstInvalid(first);
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    const form = event.currentTarget;

    // Payload собирается через FormData, а не обходом всех `[name]`: только так
    // из группы radio попадает ВЫБРАННЫЙ вариант, а заблокированные варианты
    // (недоступные цели) не попадают вовсе. Ключи предварительно заполняются
    // пустыми строками, чтобы форма всегда слала стабильный набор полей.
    const payload: Record<string, string> = {};
    for (const row of rows) {
      for (const name of fieldNames(row)) payload[name] = "";
    }
    for (const [name, value] of new FormData(form).entries()) {
      if (typeof value === "string") payload[name] = value.trim();
    }

    // Проверяем на клиенте, а не ждём ответа 422: незаполненное поле должно
    // находиться до сетевого запроса, а не после него.
    const missing = collectMissing(rows, payload);
    const problems = {
      ...Object.fromEntries(missing.map((name) => [name, ""])),
      ...wrongFormat(payload),
    };
    const count = Object.keys(problems).length;
    if (count > 0) {
      showErrors(problems);
      showResult(
        "err",
        count === 1
          ? "Одно поле нужно исправить, мы к нему перешли."
          : `Нужно исправить полей: ${count}. Мы перешли к первому.`,
        false,
      );
      return;
    }

    setErrors({});
    setSubmitting(true);
    saveDraft();

    const params = new URLSearchParams(location.search);
    const fromCabinet = params.get("from") === "cabinet";
    const token = fromCabinet ? linkToken() : null;

    try {
      const data = fromCabinet
        ? await apiFetch<BriefAccepted>(withToken("/cabinet/briefs", token), {
            method: "POST",
            body: JSON.stringify({ variant, payload }),
          })
        : await apiFetch<BriefAccepted>("/briefs", {
            method: "POST",
            body: JSON.stringify({
              variant,
              payload,
              ref_code: currentRefCode(),
              token: params.get("t"),
            }),
          });

      clearDraft();
      if (!fromCabinet) forgetRefCode();

      const pass = data.upload_token;
      if (fromCabinet) {
        sendFile.current = (file, options) =>
          uploadFile(
            withToken(
              `/cabinet/materials?name=${encodeURIComponent(file.name)}&brief_id=${data.brief_id}`,
              token,
            ),
            file,
            options,
          );
      } else if (pass) {
        sendFile.current = (file, options) =>
          uploadFile(`/briefs/materials?name=${encodeURIComponent(file.name)}`, file, {
            ...options,
            headers: { "X-Upload-Token": pass },
          });
      }
      setOutcome({
        kind: "accepted",
        cabinetUrl: data.cabinet_url,
        filesAccepted: sendFile.current !== null,
        fromCabinet,
      });
      if (sendFile.current) void uploads.start(sendFile.current);
    } catch (error) {
      showRefusal(error);
    } finally {
      setSubmitting(false);
    }
  }

  /** Анкету не приняли. Ответы остаются в форме и в черновике при любом отказе. */
  function showRefusal(error: unknown) {
    if (!(error instanceof ApiError)) {
      showResult(
        "err",
        "Нет связи с сервером. Ответы сохранены, проверьте интернет и отправьте ещё раз.",
      );
      return;
    }
    if (error.status === 422) {
      const detail = error.detail as { missing?: string[]; too_long?: string[] } | undefined;
      const tooLong = new Set(detail?.too_long);
      const next = Object.fromEntries(
        (detail?.missing ?? []).map((name) => [
          name,
          tooLong.has(name) ? "Слишком длинно, сократите" : "",
        ]),
      );
      const found = Object.keys(next).length > 0;
      if (found) showErrors(next);
      showResult(
        "err",
        found ? "Исправьте поля, отмеченные красным." : "Проверьте ответы и отправьте ещё раз.",
        !found,
      );
    } else if (error.detail === "invite_inactive") {
      setOutcome({ kind: "already" });
    } else if (error.detail === "invite_not_found") {
      showResult(
        "err",
        <>
          Приглашение не подошло: возможно, ссылка скопирована не целиком.{" "}
          <a href={location.pathname}>Открыть анкету без приглашения</a>, ответы сохранятся.
        </>,
      );
    } else if (error.status === 401) {
      showResult(
        "err",
        <>
          Вход больше не действует. Ответы сохранены: <a href="/cabinet.html">войдите</a> и откройте
          анкету ещё раз.
        </>,
      );
    } else if (error.status === 403) {
      setOutcome({ kind: "closed" });
    } else if (error.detail === "client_archived") {
      showResult("err", "Личный кабинет закрыт, напишите специалисту.");
    } else if (error.status === 429) {
      showResult("err", "Слишком много попыток. Ответы сохранены, отправьте ещё раз через минуту.");
    } else {
      showResult("err", "Не удалось отправить. Ответы сохранены, попробуйте ещё раз чуть позже.");
    }
  }

  if (outcome) {
    return (
      <BriefFormDone
        outcome={outcome}
        contactUrl={contactUrl}
        files={uploads.items}
        busy={uploads.busy}
        onRemove={uploads.remove}
        onRetry={(id) => {
          if (sendFile.current) uploads.retry(id, sendFile.current);
        }}
      />
    );
  }

  return (
    <>
      <form
        ref={formRef}
        data-variant={variant}
        noValidate
        onSubmit={handleSubmit}
        onInput={saveDraft}
        onChange={saveDraft}
      >
        {rows.map((row, index) => (
          <Row
            key={rowKey(row, index)}
            row={row}
            errors={errors}
            variant={variant}
            uploads={uploads}
          />
        ))}

        <div className="bf-submit">
          <button type="submit" className="bf-btn" disabled={submitting}>
            {submitting ? "Отправляем…" : "Отправить анкету"}
          </button>
          {footer ? <div className="bf-foot">{footer}</div> : null}
        </div>
      </form>

      <div
        ref={resultRef}
        className={result ? `bf-result is-shown is-${result.kind}` : "bf-result"}
        role="status"
        aria-live="polite"
      >
        {result?.message}
      </div>
    </>
  );
}

function rowKey(row: BriefRow, index: number): string {
  if (row.kind === "section") return `section-${row.num}`;
  if (isDecor(row) || row.kind === "pair") return `${row.kind}-${index}`;
  if (row.kind === "age") return "age";
  if (row.kind === "goal-surface") return "goal-surface";
  return row.name;
}

function Row({
  row,
  errors,
  variant,
  uploads,
}: {
  row: BriefRow;
  errors: Readonly<Record<string, string>>;
  variant: BriefVariant;
  uploads: Uploads;
}) {
  if (row.kind === "goal-surface") {
    return (
      <BriefGoalSurface
        variant={variant}
        includeGoalField={row.includeGoalField}
        invalid={new Set(Object.keys(errors))}
      />
    );
  }

  if (row.kind === "files") {
    return (
      <div className="bf-field">
        <span className="bf-field__label">Фото и видео для рекламы</span>
        <span className="bf-hint">
          Можно выбрать сразу несколько, не больше {MAX_BRIEF_FILES}. Они загрузятся после отправки
          анкеты. Если файлов под рукой нет, добавите позже в личном кабинете.
        </span>
        <FilePicker
          id="brief-files"
          label="Выбрать файлы"
          onPick={(files) => void uploads.add(files, MAX_BRIEF_FILES)}
        />
        <UploadList items={uploads.items} onRemove={uploads.remove} onRetry={() => {}} />
      </div>
    );
  }

  if (row.kind === "section") {
    return (
      <div className="bf-section__head">
        <div className="bf-section__num" aria-hidden="true">
          {row.num}
        </div>
        <h2 className="bf-section__title">{row.title}</h2>
      </div>
    );
  }

  if (row.kind === "instruction") {
    return (
      <div className="bf-instruction">
        <div className="bf-instruction__title">{row.title}</div>
        <ol>
          {row.steps.map((step, index) => (
            <li key={index}>{step}</li>
          ))}
        </ol>
      </div>
    );
  }

  if (row.kind === "notice") {
    return (
      <p className="bf-notice">
        <span aria-hidden="true">⚠️</span>
        <span>{row.text}</span>
      </p>
    );
  }

  if (row.kind === "pair") {
    return (
      <div className="bf-two">
        {row.items.map((item) => (
          <Field key={fieldNames(item).join("-")} field={item} errors={errors} />
        ))}
      </div>
    );
  }

  return <Field field={row} errors={errors} />;
}

function Field({ field, errors }: { field: BriefField; errors: Readonly<Record<string, string>> }) {
  if (field.kind === "age") {
    return (
      <div className="bf-field">
        <span className="bf-field__label">{field.label}</span>
        {field.hint ? <span className="bf-hint">{field.hint}</span> : null}
        <div className="bf-age">
          <input
            type="text"
            name="age_from"
            inputMode="numeric"
            maxLength={3}
            pattern="[0-9]{1,3}"
            placeholder="от"
            aria-label="Возраст от"
          />
          <input
            type="text"
            name="age_to"
            inputMode="numeric"
            maxLength={3}
            pattern="[0-9]{1,3}"
            placeholder="до"
            aria-label="Возраст до"
          />
        </div>
      </div>
    );
  }

  const isInvalid = field.name in errors;
  const errorText = errors[field.name] || field.error;
  const errorId = `${field.name}-error`;
  // Карточки выбора — это группа, её подписывает не <label>, а обёртка.
  const isGroup = field.kind === "choices";

  const label = (
    <>
      {field.label}
      {field.required ? (
        <span className="bf-req" aria-hidden="true">
          {" *"}
        </span>
      ) : null}
    </>
  );

  return (
    <div
      className={isInvalid ? "bf-field is-invalid" : "bf-field"}
      role={isGroup ? "group" : undefined}
      aria-labelledby={isGroup ? `${field.name}-label` : undefined}
    >
      {isGroup ? (
        <span className="bf-field__label" id={`${field.name}-label`}>
          {label}
        </span>
      ) : (
        <label className="bf-field__label" htmlFor={field.name}>
          {label}
        </label>
      )}

      {field.hint ? <span className="bf-hint">{field.hint}</span> : null}

      {field.kind === "input" && (
        <input
          id={field.name}
          name={field.name}
          type={field.type ?? "text"}
          placeholder={field.placeholder}
          autoComplete={field.autoComplete}
          inputMode={field.inputMode}
          required={field.required}
          maxLength={field.maxLength}
          pattern={field.pattern}
          aria-invalid={isInvalid || undefined}
          aria-describedby={isInvalid && errorText ? errorId : undefined}
        />
      )}

      {field.kind === "textarea" && (
        <textarea
          id={field.name}
          name={field.name}
          rows={field.rows}
          placeholder={field.placeholder}
          required={field.required}
          maxLength={field.maxLength}
          aria-invalid={isInvalid || undefined}
          aria-describedby={isInvalid && errorText ? errorId : undefined}
        />
      )}

      {field.kind === "select" && (
        <select
          id={field.name}
          name={field.name}
          defaultValue=""
          required={field.required}
          aria-invalid={isInvalid || undefined}
          aria-describedby={isInvalid && errorText ? errorId : undefined}
        >
          <option value="" disabled>
            {field.placeholder ?? "Выберите"}
          </option>
          {field.options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      )}

      {field.kind === "choices" && (
        <div className="bf-choices">
          {field.options.map((option, index) => {
            const id = `${field.name}-${index}`;
            return (
              <div className="bf-choice" key={option.value}>
                <input
                  type="radio"
                  id={id}
                  name={field.name}
                  value={option.value}
                  disabled={option.disabled}
                />
                <label htmlFor={id}>
                  <span className="bf-choice__mark" aria-hidden="true" />
                  <span>{option.label}</span>
                  {option.disabled ? <span className="bf-choice__soon">скоро</span> : null}
                </label>
              </div>
            );
          })}
        </div>
      )}

      {field.kind === "input" && field.link ? (
        <a className="bf-link" href={field.link.href} target="_blank" rel="noopener">
          {field.link.text}
        </a>
      ) : null}

      {isInvalid && errorText ? (
        <div className="bf-field__error" id={errorId}>
          {errorText}
        </div>
      ) : null}
    </div>
  );
}
