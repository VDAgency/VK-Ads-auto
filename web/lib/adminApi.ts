// Тонкая обёртка над apiFetch для операторских эндпоинтов `/api/v1/admin/*`:
// префикс, типы ответов и перевод отказов ядра на человеческий язык.

import { apiFetch, ApiError } from "@/lib/api";

/** Подписчики на «сессия больше не действует»: единая точка вместо разбора 401 на
 * каждом экране. Подписывается `page.tsx`, он и решает, показать ли вход. */
type SessionExpiredListener = () => void;
const sessionExpiredListeners = new Set<SessionExpiredListener>();

export function onSessionExpired(listener: SessionExpiredListener): () => void {
  sessionExpiredListeners.add(listener);
  return () => sessionExpiredListeners.delete(listener);
}

function sessionExpired() {
  for (const listener of sessionExpiredListeners) listener();
}

export function adminFetch<T>(path: string, init?: RequestInit): Promise<T> {
  return apiFetch<T>(`/admin${path}`, init).catch((error: unknown) => {
    if (error instanceof ApiError && error.status === 401) sessionExpired();
    throw error;
  });
}

/** Запрос с JSON-телом: почти все изменения в панели такие. */
export function adminSend<T = unknown>(
  method: "POST" | "PATCH" | "PUT" | "DELETE",
  path: string,
  body?: unknown,
): Promise<T> {
  return adminFetch<T>(path, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

/** Загрузка файла с ходом отправки: `fetch` его не сообщает. */
export function adminUpload<T>(
  path: string,
  file: File,
  onProgress: (percent: number) => void,
  signal: AbortSignal,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", `/api/v1/admin${path}`);
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(Math.round((event.loaded / event.total) * 100));
    };
    request.onload = () => {
      let body: unknown;
      try {
        body = JSON.parse(request.responseText);
      } catch {
        body = undefined;
      }
      if (request.status >= 200 && request.status < 300) {
        resolve(body as T);
        return;
      }
      if (request.status === 401) sessionExpired();
      reject(new ApiError(request.status, (body as { detail?: unknown } | undefined)?.detail));
    };
    request.onerror = () => reject(new TypeError("network"));
    request.onabort = () => reject(new DOMException("aborted", "AbortError"));
    signal.addEventListener("abort", () => request.abort(), { once: true });
    request.send(file);
  });
}

// --- словари ------------------------------------------------------------------

/** Статусы анкеты и кампании: слова общие, обе женского рода. */
export const STATUS_RU: Record<string, string> = {
  received: "Новая",
  parsed: "В работе",
  prepared: "Создана, показы выключены",
  launched: "Показы идут",
  moderation: "На проверке VK",
  stopped: "Остановлена",
  failed: "Ошибка",
  // Значения из старых записей.
  active: "Показы идут",
  paused: "Остановлена",
};

export const VARIANT_RU: Record<string, string> = {
  individual: "Физлицо",
  community: "Бизнес",
};

/** Состояния проверки рекламного кабинета. `ok` встречается в старых записях. */
export const HEALTH_RU: Record<string, string> = {
  healthy: "доступ работает",
  ok: "доступ работает",
  unauthorized: "доступ не принят",
  error: "VK не ответил",
  unknown: "ещё не проверяли",
};

const BAD_HEALTH = new Set(["unauthorized", "error"]);

/** Только при этих состояниях `health_error` относится к текущей проверке. */
export function isHealthBad(health: string): boolean {
  return BAD_HEALTH.has(health);
}

export const RUNNING_STATUSES = new Set(["launched", "moderation"]);
export const STARTABLE_STATUSES = new Set(["prepared", "stopped"]);

// --- типы ---------------------------------------------------------------------

export type AdminMe = {
  operator_id: number;
  email: string | null;
  password_set: boolean;
  tours_seen: string[];
};

export type Overview = {
  clients: number;
  pending: number;
  recent: number;
  campaigns: number;
  /** Создание рекламы в VK включено на сервере. */
  vk_enabled: boolean;
};

export type ClientRow = {
  id: number;
  full_name: string | null;
  email: string | null;
  phone: string | null;
  telegram: string | null;
  brief_count: number;
  display_name: string;
  archived: boolean;
  possible_duplicate_of_id: number | null;
  connection_state: string;
  connection_state_title: string;
  created_at: string;
};

export type Paged<T> = { items: T[]; total: number; page: number; pages: number };

export type ClientBrief = {
  id: number;
  variant: string;
  status: string;
  source: string;
  created_at: string;
};

export type ClientBankDetails = {
  payer_name: string;
  bank_name: string;
  bik: string;
  settlement_account: string;
  correspondent_account: string;
};

export type DuplicateRef = {
  id: number;
  display_name: string;
  email: string | null;
  phone: string | null;
  telegram: string | null;
};

export type ConnectionMethod = {
  method: string;
  title: string;
  available: boolean;
  reason: string | null;
};

export type ConnectionRequest = {
  id: number;
  status: string;
  cabinet_ref: string | null;
  cabinet_title: string | null;
  sent_at: string | null;
  last_error: string | null;
  // Поля автомата kotbot: старая версия ядра их не присылает.
  channel?: string;
  message_text?: string;
  found_external_id?: string | null;
  found_title?: string | null;
  warned_at?: string | null;
  repeated_at?: string | null;
};

export type Connection = {
  /** connected | review | creating | waiting_keys | attention | not_started */
  state: string;
  state_title: string;
  /** kotbot | client_keys | agency | oauth */
  method: string;
  method_title: string;
  method_is_default: boolean;
  attempt: number;
  methods: ConnectionMethod[];
  ad_account: {
    id: number;
    title: string;
    external_id: string;
    health: string;
    health_checked_at: string | null;
    balance_rub: string | null;
  } | null;
  request: ConnectionRequest | null;
};

export type KotbotCandidate = { external_ref: string; title: string };

export type KotbotAction = {
  outcome: string;
  candidates: KotbotCandidate[];
  connection: Connection;
};

export type ClientDetail = {
  id: number;
  full_name: string | null;
  email: string | null;
  phone: string | null;
  telegram: string | null;
  display_name: string;
  tax_id: string | null;
  email_confirmed: boolean;
  password_set: boolean;
  telegram_connected: boolean;
  archived_at: string | null;
  created_at: string;
  briefs: ClientBrief[];
  bank_details: ClientBankDetails | null;
  possible_duplicate_of: DuplicateRef | null;
  connection: Connection;
  last_notification: {
    kind: string;
    channel: string | null;
    status: string;
    created_at: string;
  } | null;
};

export type Discount = {
  id: number;
  percent: number;
  month: string;
  status: string;
  status_title: string;
  applied_at: string | null;
};

export type Material = {
  id: number;
  media_type: string;
  name: string;
  size_bytes: number;
  created_at: string;
  brief_id: number | null;
  used: boolean;
};

export type MaterialsOut = { items: Material[]; used_bytes: number; limit_bytes: number };

export type BriefListItem = {
  contact: string;
  contact_name: string | null;
  variant: string;
  channel: string;
  waiting_days: number;
  brief_id: number | null;
};

/** Строка полного списка анкет, включая пришедшие без приглашения. */
export type BriefAllItem = {
  brief_id: number;
  variant: string;
  status: string;
  source: string;
  created_at: string;
  client_id: number | null;
  client_name: string | null;
};

export type CampaignRow = {
  id: number;
  brief_id: number;
  client_id: number | null;
  client_name: string | null;
  ad_account_title: string | null;
  ad_account_external_id: string | null;
  status: string;
  objective: string;
  created_at: string;
  /** `false`: только подготовлена у нас, в VK её нет. */
  in_vk: boolean;
};

export type BriefField = { n: number; label: string; value: string };

export type BriefCard = {
  brief_id: number;
  variant: string;
  status: string;
  client: {
    full_name: string | null;
    email: string | null;
    phone: string | null;
    telegram: string | null;
    id: number | null;
  };
  fields: BriefField[];
  has_creative: boolean;
  campaign_status?: string | null;
  campaign_in_vk?: boolean;
  /** Куда ведёт реклама, как это поняло ядро. */
  surface_title?: string;
  surface_needs_creative?: boolean;
  launch_goal_title?: string;
  cabinet_step_available?: boolean;
  cabinet_step_own_cabinet_exists?: boolean;
  cabinet_step_blocked_reason?: string | null;
  unknown?: number[];
};

export type InviteResult = {
  invite_id: number;
  status: string;
  channel: string;
  fallback_text: string | null;
  error: string | null;
  fallback_email?: string | null;
};

/** Рекламный кабинет. Поля с токеном нет и быть не может, только `token_tail`. */
export type AdAccount = {
  id: number;
  title: string;
  external_id: string;
  username: string | null;
  token_tail: string;
  advertiser_kind: string;
  advertiser_name: string | null;
  advertiser_inn: string | null;
  client_id: number | null;
  client_name: string | null;
  status: string;
  health: string;
  health_checked_at: string | null;
  health_error: string | null;
  balance_rub: string | null;
  is_usable: boolean;
  /** Предупреждение при добавлении, например о токене на одни сутки. */
  note?: string | null;
};

export type LaunchGoal = { code: string; title: string; implemented: boolean };

export type LaunchOutcome = {
  campaign_status: string;
  campaign_id: number;
  message: string;
  in_vk: boolean;
};

export type LaunchPreview = {
  client_name: string | null;
  client_tax_id: string | null;
  object_url: string;
  surface_title: string;
  goal_title: string;
  budget_text: string;
  term_text: string;
  ad_account_id: number;
  ad_account_title: string;
  ad_account_external_id: string;
  ad_account_client_id: number | null;
  ad_account_client_name: string | null;
  ad_account_balance_rub: string | null;
  daily_budget_rub: number | null;
  balance_below_daily_budget: boolean;
  client_mismatch: boolean;
  /** Последний день рекламы; `null` — срок не распознан, создание отклонят. */
  end_date: string | null;
  min_daily_budget_rub: number;
  budget_below_minimum: boolean;
};

export type StartPreview = {
  campaign_id: number;
  name: string;
  status: string;
  daily_budget_rub: number | null;
  term_days: number | null;
  end_date: string | null;
  ad_account_id: number | null;
  ad_account_title: string | null;
  ad_account_external_id: string | null;
  can_start: boolean;
  blocker_code: string | null;
  blocker_message: string | null;
};

export type CampaignStopOut = {
  campaign_id: number;
  status: string;
  external_id: string | null;
  outcome: string;
  message: string;
};

export type Metrics = {
  spent: number;
  shows: number;
  clicks: number;
  results: number;
  ctr: number | null;
  cost_per_result: number | null;
};

export type Measured = { has_data: boolean; incomplete: boolean; metrics: Metrics | null };

export type AnalyticsPoint = {
  date: string;
  spent: number | null;
  shows: number | null;
  clicks: number | null;
  results: number | null;
};

export type Analytics = Measured & {
  period: string;
  date_from: string | null;
  date_to: string;
  points: AnalyticsPoint[];
  comparison: {
    date_from: string;
    date_to: string;
    metrics: Metrics;
    change_percent: Record<keyof Metrics, number | null>;
  } | null;
  clients: (Measured & { client_id: number | null; client_name: string })[];
  campaigns: (Measured & {
    campaign_id: number;
    title: string;
    status: string;
    status_title: string;
    client_id: number | null;
    client_name: string;
  })[];
  ad_accounts: {
    ad_account_id: number;
    external_id: string;
    title: string;
    balance_rub: string | null;
    checked_at: string | null;
  }[];
};

export type UserbotSession = {
  sender_id: number;
  authorized: boolean;
  unreachable: boolean;
  phone_masked: string | null;
};

export type UserbotChannel = {
  configured: boolean;
  available: boolean;
  sessions: UserbotSession[];
};

export type KotbotChannel = { configured: boolean; healthy: boolean };

export type ChannelsOut = { userbot: UserbotChannel; kotbot: KotbotChannel };

export type CommunityTokenOut = {
  community_id: string;
  community_name: string;
  connected: boolean;
  reason: string;
};

export type SurfaceOut = {
  kind: string;
  title: string;
  hint: string;
  available: boolean;
  goal: string;
  goal_title: string;
  needs_creative: boolean;
  min_daily_budget_rub: number;
};

export type PanelSettings = { default_connection_method: string; methods: ConnectionMethod[] };

// --- отказы ядра ----------------------------------------------------------------

/** Код отказа → что случилось и что делать. Один словарь на всю панель: коды в ядре общие. */
const ERRORS: Record<string, string> = {
  // вход и доступ
  wrong_password: "Текущий пароль не подошёл. Проверьте его и попробуйте ещё раз.",
  password_not_set: "Пароля ещё нет. Задайте его в боте командой /set_password.",
  reset_link_invalid: "Ссылка устарела или уже использована. Запросите новую.",
  email_taken: "Эта почта уже занята другим администратором.",
  invalid_email: "Проверьте адрес почты, в нём ошибка.",

  // клиенты
  client_exists: "Клиент с таким контактом уже есть.",
  client_not_found: "Такого клиента уже нет. Вернитесь к списку и обновите его.",
  client_archived: "Клиент в архиве. Сначала верните его из архива.",
  client_not_archived: "Удалить можно только клиента из архива.",
  campaign_running: "У клиента идут показы. Сначала остановите кампанию.",
  same_client: "Это один и тот же клиент.",
  invalid_contact: "Не получилось распознать контакт. Нужны почта, @имя в Telegram или телефон.",
  contact_required: "У клиента должен остаться хотя бы один контакт.",
  name_required: "Укажите имя или название.",
  full_name_required: "Сначала укажите имя или название клиента в «Данных и реквизитах».",
  invalid_tax_id: "ИНН состоит из 10 или 12 цифр. Проверьте, нет ли ошибки.",
  tax_id_required: "Сначала укажите ИНН клиента в «Данных и реквизитах».",
  value_too_long: "Слишком длинный текст, сократите его.",
  confirmation_mismatch: "Имя не совпало. Введите его точно как на карточке.",

  // подключение
  method_unavailable: "Этот способ сейчас недоступен.",
  auto_disabled: "Создание рекламных кабинетов через kotbot сейчас выключено на сервере.",
  kotbot_not_configured: "kotbot ещё не настроен на сервере. Обратитесь к разработчику.",
  wrong_method: "У клиента выбран другой способ подключения. Сначала смените его.",
  already_connected: "Рекламный кабинет уже подключён.",
  no_request: "Открытого запроса нет. Начните подключение заново.",
  wrong_status: "Состояние запроса изменилось. Обновите страницу и посмотрите, что дальше.",
  too_early: "Напоминать пока рано: ключи обычно приходят не сразу.",
  already_repeated: "Напоминание уже отправляли, второй раз оно не уйдёт.",
  bad_keys: "VK не принял эти ключи. Проверьте, что скопировали их целиком.",
  token_limit: "У этого рекламного кабинета слишком много выданных доступов.",
  other_client: "Этот рекламный кабинет уже закреплён за другим клиентом.",
  vk_unavailable: "VK сейчас не отвечает. Попробуйте через минуту.",
  vk_unreachable: "VK сейчас не отвечает. Попробуйте через минуту.",
  encryption_key_missing: "На сервере не настроено хранение ключей. Обратитесь к разработчику.",
  not_found: "Этого запроса уже нет. Обновите страницу.",

  // рекламные кабинеты
  invalid_token: "VK не принял этот ключ доступа. Проверьте, что он скопирован целиком.",
  duplicate_account: "Этот рекламный кабинет уже добавлен.",
  ad_account_client_mismatch:
    "Этот рекламный кабинет закреплён за другим клиентом, деньги спишутся не с того счёта. " +
    "Выберите другой.",
  advertiser_mismatch:
    "ИНН рекламодателя в рекламном кабинете не совпадает с ИНН в анкете. Выберите другой " +
    "рекламный кабинет или исправьте анкету.",
  no_ad_account: "Рекламного кабинета ещё нет. Сначала подключите его клиенту.",
  ambiguous_ad_account: "Рекламных кабинетов несколько, выберите нужный.",
  ad_account_not_found: "Этого рекламного кабинета уже нет. Выберите другой.",
  ad_account_token_unavailable:
    "Доступ к этому рекламному кабинету не работает. Обновите ключи или выберите другой.",

  // создание кабинета через агентство
  agency_disabled:
    "Создание рекламных кабинетов через агентство пока выключено. Выберите другой способ подключения.",
  vk_oauth_not_configured: "Доступ агентства к VK ещё не настроен. Обратитесь к разработчику.",
  vk_agency_not_confirmed:
    "VK не подтвердил статус агентства, создать рекламный кабинет не получится. " +
    "Выберите другой способ подключения.",
  vk_rejected_client_data: "VK не принял имя или ИНН клиента. Проверьте их и попробуйте снова.",
  vk_client_not_found: "VK ещё не показывает нового клиента. Попробуйте через минуту.",
  vk_oauth_invalid_credentials: "VK не принял ключи агентства. Обратитесь к разработчику.",
  vk_oauth_rejected: "VK отклонил запрос агентства. Обратитесь к разработчику.",
  vk_oauth_unavailable: "VK сейчас не отвечает. Попробуйте через минуту.",
  token_issuance_failed:
    "Клиента в VK завели, но доступ к рекламному кабинету получить не удалось. Повторять не нужно, " +
    "обратитесь к разработчику.",
  cabinet_persist_failed:
    "Рекламный кабинет в VK создан, но сохранить его у нас не получилось. Повторять не нужно, " +
    "обратитесь к разработчику.",
  cabinet_duplicate:
    "Такой рекламный кабинет у нас уже есть. Повторять не нужно, обратитесь к разработчику.",
  cabinet_client_gone:
    "Пока создавали рекламный кабинет, клиента удалили. Обратитесь к разработчику.",

  // анкета и кампания
  brief_not_found: "Этой анкеты уже нет. Вернитесь к карточке клиента.",
  campaign_not_found: "Этой кампании уже нет. Обновите список.",
  campaign_already_exists: "По этой анкете кампания уже создана.",
  goal_not_supported: "Эта цель рекламы пока не работает. Выберите другую.",
  senler_not_connected:
    "К сообществу не подключён чат-бот Senler, заявки будет некому принять. Проверьте подключение " +
    "в настройках.",
  term_not_set: "Не понятен срок рекламы. Впишите его в анкету, например «2 недели» или «10 дней».",
  budget_below_minimum:
    "Бюджет в день меньше, чем разрешает площадка. Увеличьте бюджет в анкете или сократите срок.",
  campaign_stop_failed:
    "VK не подтвердил остановку, показы могут идти. Повторите через минуту или остановите " +
    "кампанию в рекламном кабинете.",
  hashtags_invalid_tag: "В хэштегах можно использовать только буквы, цифры и «_».",
  hashtags_too_many: "Хэштегов больше десяти, уберите лишние.",
  hashtags_tag_too_long: "Один из хэштегов длиннее 50 символов, сократите его.",
  hashtags_text_too_long: "Текст вместе с хэштегами слишком длинный, сократите его.",
  hashtags_not_supported: "Здесь нет текста объявления, хэштеги не нужны.",

  // материалы
  upload_interrupted: "Загрузка прервалась. Попробуйте ещё раз.",
  material_not_found: "Этого файла уже нет. Обновите список.",
  material_used: "Файл уже используется в рекламе, удалить его нельзя.",
  brief_limit: "К этой анкете уже приложено 10 файлов. Удалите лишние.",
  client_quota: "У клиента закончилось место для файлов. Удалите ненужные.",
  too_large: "Файл слишком большой: фото до 10 МБ, видео до 150 МБ.",
  media_too_large: "Файл слишком большой для рекламы.",
  unsupported_type: "Подходят фото JPG и PNG, видео MP4 и MOV.",
  empty_file: "Файл пустой. Выберите другой.",
  no_space: "На сервере закончилось место. Обратитесь к разработчику.",

  // аналитика
  invalid_period: "Проверьте даты: начало не позже конца, и не в будущем.",
  period_too_long: "Слишком длинный период. Выберите покороче.",

  // Senler
  community_unreachable:
    "VK не принял ключ сообщества. Проверьте, что он действует и выпущен для нужного сообщества.",
};

const RUSSIAN = /[а-яё]/i;

/** Код отказа: ядро присылает его строкой либо полем `code`/`error`. */
export function errorCode(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  const detail = error.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object") {
    const { code, error: legacy } = detail as { code?: unknown; error?: unknown };
    if (typeof code === "string") return code;
    if (typeof legacy === "string") return legacy;
  }
  return null;
}

/** Поле структурированного отказа, например `client_id` у `client_exists`. */
export function errorField(error: unknown, name: string): unknown {
  if (!(error instanceof ApiError) || !error.detail || typeof error.detail !== "object") {
    return undefined;
  }
  return (error.detail as Record<string, unknown>)[name];
}

/** Понятная причина отказа. Незнакомый код не показываем: оператору он ничего не скажет. */
export function errorText(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Нет связи с сервером. Проверьте интернет и попробуйте ещё раз.";
  }
  const reason = errorField(error, "reason");
  if (typeof reason === "string" && RUSSIAN.test(reason)) return reason;
  const message = errorField(error, "message");
  if (typeof message === "string" && RUSSIAN.test(message)) return message;
  const issues = errorField(error, "issues");
  if (Array.isArray(issues) && issues.length) return issues.join(" ");

  const code = errorCode(error);
  if (code && ERRORS[code]) {
    const vkClient = errorField(error, "vk_client_id");
    return vkClient ? `${ERRORS[code]} Номер клиента в VK: ${String(vkClient)}.` : ERRORS[code];
  }
  if (code && RUSSIAN.test(code)) return code;
  if (error.status === 401) return "Нужно войти заново.";
  if (error.status === 404) return "Этого уже нет. Обновите страницу.";
  if (error.status === 429) return "Слишком много попыток. Подождите минуту и повторите.";
  if (error.status >= 500) return "На сервере ошибка. Попробуйте через минуту.";
  return "Не получилось. Проверьте, что всё заполнено верно, и попробуйте ещё раз.";
}

/** Контакты клиента одной строкой. */
export function contactLine(client: {
  email: string | null;
  phone: string | null;
  telegram: string | null;
}): string {
  return [client.email, client.phone, client.telegram].filter(Boolean).join(" · ");
}

/** Причина из поля ответа (`last_error`): бывает и кодом, и готовым текстом. */
export function reasonText(reason: string | null | undefined): string | null {
  if (!reason) return null;
  if (ERRORS[reason]) return ERRORS[reason];
  return RUSSIAN.test(reason) ? reason : "Причина не распознана. Попробуйте ещё раз.";
}
