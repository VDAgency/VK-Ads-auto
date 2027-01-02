// Единственная точка обращения фронта к внутреннему API ядра (/api/v1).
//
// Здесь только транспорт. Никакой бизнес-логики: она живёт в ядре
// (CLAUDE.md §1.3, PROJECT.md решение 3.4). Статический экспорт Next не имеет
// рантайма — route handlers, server actions и cookies() запрещены самой
// сборкой, поэтому все вызовы уходят из браузера.

/** Ошибка API. `detail` — содержимое поля `detail` из ответа ядра, если оно было. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail?: unknown,
  ) {
    super(`API ${status}`);
    this.name = "ApiError";
  }
}

/**
 * Запрос к `/api/v1<path>`.
 *
 * Cookie сессии кабинета и админки уходят автоматически
 * (`credentials: "same-origin"`). Бросает `ApiError` на любой не-2xx:
 * 401 — нет сессии, 422 — незаполненные поля (список в `detail.missing`),
 * 429 — превышен лимит запросов.
 */
export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  // FormData сам проставляет multipart-границу, поэтому Content-Type
  // навязываем только строковому телу (JSON).
  if (typeof init?.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`/api/v1${path}`, {
    credentials: "same-origin",
    ...init,
    headers,
  });

  if (!response.ok) {
    let detail: unknown;
    try {
      detail = ((await response.json()) as { detail?: unknown }).detail;
    } catch {
      detail = undefined;
    }
    throw new ApiError(response.status, detail);
  }

  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

// --- реквизиты для документов (зеркало `core/api/v1/cabinet.py`, spec §E) --

/** Поля реквизитов — тело `PUT /cabinet/bank-details` и форма сохранённых данных. */
export type BankDetailsInput = {
  payer_name: string;
  bank_name: string;
  bik: string;
  settlement_account: string;
  correspondent_account: string;
};

export type BankDetailsOut = BankDetailsInput;

/** Ответ `GET /cabinet/bank-details`: сохранённые реквизиты (или их нет) + подсказка из брифа. */
export type BankDetailsView = {
  bank_details: BankDetailsOut | null;
  brief_hint: string | null;
};

export type BankDetailsSaveOut = { bank_details: BankDetailsOut };

/** Ошибки по полям из 422-ответа `PUT /cabinet/bank-details` — код на поле. */
export type BankDetailsFieldErrors = Record<string, string>;

/** Токен добавляется в путь, только если он есть: клиент, пришедший по
 * ссылке входа без cookie-сессии (`request-link`, password уже установлен —
 * ядро тогда не выдаёт cookie), иначе останется без доступа к своему
 * же кабинету на этой странице (та же граница, что `GET /cabinet?token=`). */
export function withToken(path: string, token?: string | null): string {
  if (!token) return path;
  return `${path}${path.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}`;
}

export function getBankDetails(token?: string | null): Promise<BankDetailsView> {
  return apiFetch<BankDetailsView>(withToken("/cabinet/bank-details", token));
}

export function saveBankDetails(
  input: BankDetailsInput,
  token?: string | null,
): Promise<BankDetailsSaveOut> {
  return apiFetch<BankDetailsSaveOut>(withToken("/cabinet/bank-details", token), {
    method: "PUT",
    body: JSON.stringify(input),
  });
}

/** Извлечь пофайловые ошибки из `ApiError` 422, если ответ имел форму `{errors: {...}}`. */
export function bankDetailsFieldErrors(error: unknown): BankDetailsFieldErrors | null {
  if (
    error instanceof ApiError &&
    error.status === 422 &&
    error.detail &&
    typeof error.detail === "object"
  ) {
    const errors = (error.detail as { errors?: unknown }).errors;
    if (errors && typeof errors === "object") {
      return errors as BankDetailsFieldErrors;
    }
  }
  return null;
}

/** Скачать файл и дать ему адрес внутри страницы: без пропуска, в отличие от адреса ядра. */
export async function fetchFileUrl(path: string): Promise<string> {
  const response = await fetch(`/api/v1${path}`, { credentials: "same-origin" });
  if (!response.ok) throw new ApiError(response.status);
  return URL.createObjectURL(await response.blob());
}

// --- загрузка файлов -------------------------------------------------------

export type UploadOptions = {
  onProgress: (share: number) => void;
  signal: AbortSignal;
  headers?: Record<string, string>;
};

/**
 * Отправить файл телом запроса (`/api/v1<path>`). XMLHttpRequest, а не `apiFetch`: только
 * он сообщает, сколько уже отправлено. Отказ ядра — `ApiError`, обрыв связи — `TypeError`
 * (как у fetch), отмена — `AbortError`.
 */
export function uploadFile<T>(path: string, file: File, options: UploadOptions): Promise<T> {
  return new Promise((resolve, reject) => {
    if (options.signal.aborted) {
      reject(new DOMException("aborted", "AbortError"));
      return;
    }
    const request = new XMLHttpRequest();
    request.open("POST", `/api/v1${path}`);
    for (const [name, value] of Object.entries(options.headers ?? {})) {
      request.setRequestHeader(name, value);
    }
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) options.onProgress(event.loaded / event.total);
    };
    request.onload = () => {
      let body: unknown;
      try {
        body = JSON.parse(request.responseText);
      } catch {
        body = undefined;
      }
      if (request.status >= 200 && request.status < 300) resolve(body as T);
      else reject(new ApiError(request.status, (body as { detail?: unknown } | undefined)?.detail));
    };
    request.onerror = () => reject(new TypeError("network"));
    request.onabort = () => reject(new DOMException("aborted", "AbortError"));
    options.signal.addEventListener("abort", () => request.abort(), { once: true });
    request.send(file);
  });
}

// --- подсказки -------------------------------------------------------------

/** Запомнить, что набор подсказок просмотрен: на других устройствах он не повторится. */
export function markTourSeen(
  scope: "admin" | "cabinet",
  key: string,
  token: string | null,
): Promise<{ tours_seen: string[] }> {
  return apiFetch(withToken(`/${scope}/tours/${key}`, token), { method: "POST" });
}

// --- личный кабинет клиента (зеркало `core/api/v1/cabinet*.py`, `materials.py`) --

export type CabinetView = {
  client_id: number;
  full_name: string | null;
  email: string | null;
  phone: string | null;
  telegram: string | null;
  password_set: boolean;
  referral_url: string | null;
  email_confirmed: boolean;
  tours_seen: string[];
  /** Присланная ссылка из письма рабочая и принадлежит этому клиенту. */
  link_valid: boolean;
};

export type ClientProgress = {
  stage: "received" | "connecting" | "preparing" | "running" | "stopped";
  stage_title: string;
  next_step: string;
  steps: { key: string; title: string; status: "done" | "current" | "pending" }[];
};

export type ClientBrief = {
  id: number;
  variant: string;
  status: string;
  created_at: string;
  answers: { label: string; value: string }[];
};

export type MetricKey = "spent" | "shows" | "clicks" | "results";

export type ClientMetrics = Record<MetricKey, number> & {
  ctr: number | null;
  cost_per_result: number | null;
};

type Measured = { has_data: boolean; incomplete: boolean; metrics: ClientMetrics | null };

export type ClientAnalytics = Measured & {
  date_from: string | null;
  date_to: string;
  points: ({ date: string } & Record<MetricKey, number | null>)[];
  comparison: {
    date_from: string;
    date_to: string;
    change_percent: Record<keyof ClientMetrics, number | null>;
  } | null;
  campaigns: (Measured & {
    campaign_id: number;
    title: string;
    status: string;
    status_title: string;
    started_on: string;
  })[];
  ad_accounts: {
    ad_account_id: number;
    external_id: string;
    balance_rub: string | null;
    checked_at: string | null;
  }[];
};

export type ClientDiscount = {
  id: number;
  percent: number;
  month: string;
  status: string;
  status_title: string;
};

export type ClientMaterial = {
  id: number;
  media_type: "photo" | "video";
  name: string;
  size_bytes: number;
  created_at: string;
  used: boolean;
};

export type ClientMaterials = {
  items: ClientMaterial[];
  used_bytes: number;
  limit_bytes: number;
};

export type ClientConnection = {
  state: string;
  title: string;
  hint: string;
  method: "client_keys" | "oauth" | "specialist";
  keys_expected: boolean;
  consent_expected: boolean;
  cabinet_title: string | null;
  cabinet_number: string | null;
};

/** Ответ на анкету. `upload_token` — пропуск для файлов, `null`: файлы через личный кабинет. */
export type BriefAccepted = {
  brief_id: number;
  cabinet_url: string | null;
  upload_token: string | null;
};
