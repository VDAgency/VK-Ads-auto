// Вопросы анкеты для панели: чем отвечать на каждый.
//
// Порядок и ключи повторяют `services/brief_fields.py`: по порядку считается номер поля,
// которым правка уходит в ядро (`PATCH /admin/briefs/{id}`). Сверяет
// `tests/test_admin_panel_forms.py`. Подпись к полю в готовой анкете приходит из ядра.

import { BRIEF_SURFACES } from "@/lib/briefSurfaces";

export type FormVariant = "individual" | "community";

export type FormField = {
  key: string;
  label: string;
  hint?: string;
  type?: "text" | "tel" | "email" | "url" | "number" | "textarea";
  options?: { value: string; label: string }[];
  required?: boolean;
  maxLength: number;
};

// Значения вариантов разбирает `services/brief_parser.py`, они те же, что в анкете на сайте.

const SURFACES = BRIEF_SURFACES.filter((surface) => surface.enabled).map((surface) => ({
  value: surface.value,
  // Значок в начале подписи в обычном списке выбора только мешает читать.
  label: surface.label.replace(/^[^А-ЯЁа-яё]+/, ""),
}));

const ORG_TYPES = [
  { value: "физлицо", label: "Физлицо" },
  { value: "самозанятый", label: "Самозанятый" },
  { value: "ИП", label: "ИП" },
  { value: "ООО / юрлицо", label: "ООО или другое юрлицо" },
  { value: "иностранное юрлицо", label: "Иностранное юрлицо" },
  { value: "иностранное физлицо", label: "Иностранное физлицо" },
];

const GENDERS = [
  { value: "любой", label: "Любой" },
  { value: "женский", label: "Женский" },
  { value: "мужской", label: "Мужской" },
];

const MATERIALS = [
  { value: "есть фото", label: "Есть фото" },
  { value: "есть видео", label: "Есть видео" },
  { value: "есть фото и видео", label: "Есть фото и видео" },
  { value: "ничего нет, нужна помощь", label: "Ничего нет, нужна помощь" },
];

const PHONE: FormField = {
  key: "phone",
  label: "Телефон",
  type: "tel",
  required: true,
  maxLength: 24,
};
const TELEGRAM: FormField = { key: "telegram", label: "Telegram", hint: "@имя", maxLength: 64 };
const EMAIL: FormField = {
  key: "email",
  label: "Почта",
  type: "email",
  required: true,
  maxLength: 254,
};
const TARGET: FormField = {
  key: "target_type",
  label: "Куда привлекаем",
  options: SURFACES,
  required: true,
  maxLength: 100,
};
const GENDER: FormField = {
  key: "gender",
  label: "Пол аудитории",
  options: GENDERS,
  maxLength: 20,
};
const AGE_FROM: FormField = { key: "age_from", label: "Возраст от", type: "number", maxLength: 3 };
const AGE_TO: FormField = { key: "age_to", label: "Возраст до", type: "number", maxLength: 3 };
const GEO: FormField = {
  key: "geo",
  label: "География",
  hint: "Города, регионы или «вся Россия»",
  required: true,
  maxLength: 300,
};
// Бюджет и срок в панели пишут свободно: «40 000 ₽», «10 дней». Список с сайта здесь тесен.
const BUDGET: FormField = {
  key: "budget",
  label: "Бюджет на рекламу",
  hint: "На весь срок, например «20 000 ₽»",
  required: true,
  maxLength: 100,
};
const TERM: FormField = {
  key: "term",
  label: "Срок рекламы",
  hint: "Например «2 недели» или «10 дней»",
  required: true,
  maxLength: 100,
};
const MATERIALS_FIELD: FormField = {
  key: "materials",
  label: "Фото и видео",
  options: MATERIALS,
  maxLength: 100,
};
const MATERIALS_URL: FormField = {
  key: "materials_url",
  label: "Ссылка на материалы",
  type: "url",
  maxLength: 300,
};
const COMPETITORS: FormField = {
  key: "competitors",
  label: "Конкуренты или примеры",
  type: "textarea",
  maxLength: 1000,
};
const EXTRA: FormField = {
  key: "extra",
  label: "Что ещё важно учесть",
  type: "textarea",
  maxLength: 2000,
};
const AUDIENCE: FormField = {
  key: "audience_description",
  label: "Кого привлекаем",
  type: "textarea",
  required: true,
  maxLength: 1000,
};

export const FORM_FIELDS: Record<FormVariant, FormField[]> = {
  individual: [
    { key: "full_name", label: "Как обращаться", required: true, maxLength: 200 },
    PHONE,
    TELEGRAM,
    EMAIL,
    { key: "tax_id", label: "ИНН", required: true, maxLength: 12 },
    {
      key: "object_url",
      label: "Ссылка на страницу VK",
      type: "url",
      required: true,
      maxLength: 300,
    },
    TARGET,
    AUDIENCE,
    GENDER,
    AGE_FROM,
    AGE_TO,
    GEO,
    BUDGET,
    TERM,
    MATERIALS_FIELD,
    MATERIALS_URL,
    COMPETITORS,
    EXTRA,
  ],
  community: [
    { key: "full_name", label: "Контактное лицо", required: true, maxLength: 200 },
    { key: "company", label: "Компания или проект", maxLength: 200 },
    PHONE,
    TELEGRAM,
    EMAIL,
    { key: "niche", label: "Чем занимается", required: true, maxLength: 200 },
    {
      key: "org_type",
      label: "Форма организации",
      options: ORG_TYPES,
      required: true,
      maxLength: 60,
    },
    { key: "tax_id", label: "ИНН, ОГРН или ОГРНИП", required: true, maxLength: 15 },
    { key: "org_name", label: "Название организации", maxLength: 200 },
    TARGET,
    { key: "object_url", label: "Ссылка, куда ведём", type: "url", required: true, maxLength: 300 },
    { key: "site_url", label: "Сайт", type: "url", maxLength: 300 },
    {
      key: "product_description",
      label: "Что продвигаем",
      type: "textarea",
      required: true,
      maxLength: 1000,
    },
    { key: "avg_check", label: "Средний чек", maxLength: 100 },
    { key: "usp", label: "Чем лучше конкурентов", type: "textarea", maxLength: 1000 },
    { key: "offers", label: "Акции и предложения", type: "textarea", maxLength: 1000 },
    AUDIENCE,
    GENDER,
    AGE_FROM,
    AGE_TO,
    GEO,
    { key: "exclusions", label: "Кому не показывать", maxLength: 500 },
    { key: "goal", label: "Цель рекламы", maxLength: 200 },
    BUDGET,
    TERM,
    MATERIALS_FIELD,
    MATERIALS_URL,
    COMPETITORS,
    EXTRA,
  ],
};

/** Поле по номеру из карточки; незнакомый вариант анкеты правится обычным текстом. */
export function fieldControl(variant: string, n: number): FormField | undefined {
  return FORM_FIELDS[variant as FormVariant]?.[n - 1];
}

/** Ключи полей из отказа ядра → подписи для человека. */
export function fieldLabels(keys: string[]): string {
  const known = [...FORM_FIELDS.individual, ...FORM_FIELDS.community];
  return keys
    .map((key) => known.find((field) => field.key === key)?.label ?? key)
    .map((label) => `«${label}»`)
    .join(", ");
}
