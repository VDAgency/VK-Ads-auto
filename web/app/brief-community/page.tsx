import type { Metadata } from "next";
import Link from "next/link";

import { BriefForm, type BriefRow } from "@/components/BriefForm";
import { SwitchForm } from "@/components/SwitchForm";
import { siteContacts } from "@/lib/site";

import "../brief.css";

export const metadata: Metadata = {
  title: "Анкета: реклама для бизнеса | VK Ads Auto",
};

const BUDGET_OPTIONS = [
  { value: "5 000 ₽", label: "5 000 ₽" },
  { value: "10 000 ₽", label: "10 000 ₽" },
  { value: "15 000 ₽", label: "15 000 ₽" },
  { value: "20 000 ₽", label: "20 000 ₽" },
  { value: "25 000 ₽", label: "25 000 ₽" },
  { value: "30 000 ₽", label: "30 000 ₽" },
  { value: "до 50 000 ₽", label: "до 50 000 ₽" },
  { value: "готов обсудить", label: "Готов(а) обсудить" },
];

const TERM_OPTIONS = [
  { value: "1 неделя", label: "1 неделя" },
  { value: "2 недели", label: "2 недели" },
  { value: "1 месяц", label: "1 месяц" },
  { value: "нужна консультация", label: "Нужна консультация" },
];

// Значения материалов разбирает `parse_materials` в services/brief_parser.py
// по ключевым словам «фото» / «видео» / «ничего нет» — менять только вместе с ним.
const MATERIALS_OPTIONS = [
  { value: "есть фото", label: "Да, есть фото" },
  { value: "есть видео", label: "Да, есть видео" },
  { value: "есть фото и видео", label: "Есть и фото, и видео" },
  { value: "ничего нет, нужна помощь", label: "Ничего нет, нужна помощь" },
];

// Значения разбирает `parse_org_type` в services/brief_parser.py.
const ORG_TYPE_OPTIONS = [
  { value: "физлицо", label: "Физ. лицо" },
  { value: "самозанятый", label: "Самозанятый" },
  { value: "ИП", label: "ИП" },
  { value: "ООО / юрлицо", label: "ООО / Юр. лицо" },
  { value: "иностранное юрлицо", label: "Иностранное юр. лицо" },
  { value: "иностранное физлицо", label: "Иностранное физ. лицо" },
];

// Состав строк = состав COMMUNITY_FIELDS в services/brief_fields.py, но НЕ их
// порядок: вкладки цели (goal-surface, см. web/components/BriefGoalSurface.tsx)
// рендерят target_type/object_url/goal не на канонических позициях списка
// (например, скрытое поле `goal` уезжает из конца формы в блок цели).
// Нумерация правок `номер.значение` берётся из порядка COMMUNITY_FIELDS,
// а не из DOM — менять состав полей можно только синхронно со списком,
// порядок вёрстки от него независим.
const ROWS: BriefRow[] = [
  { kind: "section", num: 1, title: "Контактная информация" },
  {
    kind: "pair",
    items: [
      {
        kind: "input",
        name: "full_name",
        maxLength: 120,
        label: "ФИО",
        placeholder: "Фамилия Имя Отчество",
        autoComplete: "name",
        required: true,
        error: "Укажите имя",
      },
      {
        kind: "input",
        name: "company",
        maxLength: 200,
        label: "Компания / проект",
        placeholder: "Название бизнеса",
      },
    ],
  },
  {
    kind: "pair",
    items: [
      {
        kind: "input",
        name: "phone",
        maxLength: 24,
        label: "Телефон / WhatsApp",
        type: "tel",
        inputMode: "tel",
        placeholder: "+7 (___) ___-__-__",
        autoComplete: "tel",
        required: true,
        error: "Укажите телефон",
      },
      {
        kind: "input",
        name: "telegram",
        maxLength: 64,
        label: "Telegram",
        placeholder: "@username",
      },
    ],
  },
  {
    kind: "input",
    name: "email",
    maxLength: 254,
    label: "E-mail",
    type: "email",
    placeholder: "name@mail.ru",
    autoComplete: "email",
    required: true,
    error: "Укажите почту",
  },
  {
    kind: "input",
    name: "niche",
    maxLength: 200,
    label: "Ниша / сфера деятельности",
    placeholder: "Например: доставка еды, фитнес, интернет-магазин одежды…",
    required: true,
    error: "Укажите нишу",
  },
  {
    kind: "choices",
    name: "org_type",
    label: "Тип организации",
    required: true,
    error: "Выберите форму организации",
    options: ORG_TYPE_OPTIONS,
  },
  {
    kind: "input",
    name: "tax_id",
    maxLength: 15,
    pattern: "[0-9]{10,15}",
    label: "ИНН / ОГРН / ОГРНИП",
    hint: "Так требует закон о рекламе — нужно точно указать, кто рекламодатель. Без ИНН мы не сможем оформить вашу рекламу",
    placeholder: "Например: 7707083893",
    inputMode: "numeric",
    required: true,
    error: "Укажите ИНН",
  },
  {
    kind: "input",
    name: "org_name",
    maxLength: 200,
    label: "Наименование организации (для юр. лиц)",
    placeholder: "ООО «Название»",
  },

  { kind: "section", num: 2, title: "Цель рекламы и объект продвижения" },
  // Вкладки цели + площадка внутри неё + ссылка на объект — один блок
  // (web/components/BriefGoalSurface.tsx). Раньше «Что хотите получить?» было
  // отдельным необязательным вопросом в конце формы (поле `goal`), значение
  // которого сервер не читал (цель выводится из target_type,
  // `services/goals.goal_for_target_type`) — теперь оно заполняется
  // автоматически по выбранной вкладке и осталось только как заметка в
  // карточке оператора.
  { kind: "goal-surface", includeGoalField: true },

  { kind: "section", num: 3, title: "О продукте и услуге" },
  {
    kind: "input",
    name: "site_url",
    maxLength: 300,
    label: "Ссылка на сайт (если есть)",
    type: "url",
    placeholder: "https://yoursite.ru",
  },
  {
    kind: "textarea",
    name: "product_description",
    maxLength: 1000,
    label: "Краткое описание продукта или услуги",
    hint: "Что продаёте? В чём суть? Какую проблему решаете?",
    placeholder: "Опишите продукт: что это, для кого, какой результат получает клиент…",
    required: true,
    error: "Опишите продукт или услугу",
  },
  {
    kind: "input",
    name: "avg_check",
    maxLength: 100,
    label: "Средний чек / диапазон цен",
    placeholder: "Например: от 3 000 до 15 000 ₽",
  },
  {
    kind: "textarea",
    name: "usp",
    maxLength: 1000,
    label: "Ваше УТП: чем вы лучше конкурентов",
    hint: "Почему клиенту стоит выбрать именно вас?",
    placeholder: "Бесплатная доставка, гарантия возврата, уникальная технология…",
  },
  {
    kind: "textarea",
    name: "offers",
    maxLength: 1000,
    label: "Есть ли актуальные акции, скидки, спецпредложения?",
    rows: 3,
    placeholder: "Например: первый урок бесплатно, скидка 20% до конца месяца…",
  },

  { kind: "section", num: 4, title: "Целевая аудитория" },
  {
    kind: "textarea",
    name: "audience_description",
    maxLength: 1000,
    label: "Кто ваш идеальный клиент?",
    hint: "Опишите типичного покупателя: кто он, чем занимается, какая у него боль?",
    placeholder: "Женщины 25–45, мамы в декрете, хотят подработку на дому…",
    required: true,
    error: "Опишите аудиторию",
  },
  // Пол и возраст — отдельными строками, а не парой: три карточки пола не
  // помещаются в половину ширины и переносятся, оставляя рваную пустоту.
  {
    kind: "choices",
    name: "gender",
    label: "Пол",
    options: [
      { value: "мужской", label: "Мужской" },
      { value: "женский", label: "Женский" },
      { value: "любой", label: "Любой" },
    ],
  },
  { kind: "age", label: "Возраст", hint: "Оставьте пустым, если возраст неважен" },
  {
    kind: "input",
    name: "geo",
    maxLength: 300,
    label: "География продвижения",
    hint: "Города, регионы, районы. Если вся Россия, так и напишите",
    placeholder: "Москва, МО, Санкт-Петербург / вся Россия",
    required: true,
    error: "Укажите географию",
  },
  {
    kind: "input",
    name: "exclusions",
    maxLength: 500,
    label: "Кому НЕ нужно показывать рекламу?",
    hint: "Исключения: конкуренты, нецелевые города, возрастные группы",
    placeholder: "Например: дети до 18, конкуренты…",
  },

  { kind: "section", num: 5, title: "Бюджет и сроки" },
  {
    kind: "select",
    name: "budget",
    label: "Рекламный бюджет",
    hint: "Сумма, которую вы готовы вложить в рекламу (без учёта оплаты за настройку)",
    placeholder: "Выберите бюджет",
    required: true,
    error: "Укажите бюджет",
    options: BUDGET_OPTIONS,
  },
  {
    kind: "select",
    name: "term",
    label: "На какой срок планируете?",
    placeholder: "Выберите срок",
    required: true,
    error: "Укажите срок",
    options: TERM_OPTIONS,
  },

  { kind: "section", num: 6, title: "Рекламные материалы" },
  {
    kind: "notice",
    text: "Рекламный материал должен соответствовать тому, что вы продаёте — иначе модерация VK его отклонит.",
  },
  {
    kind: "choices",
    name: "materials",
    label: "Есть ли у вас фото или видео для рекламы?",
    options: MATERIALS_OPTIONS,
  },
  {
    kind: "input",
    name: "materials_url",
    maxLength: 300,
    label: "Ссылка на рекламные материалы",
    hint: "Пришлите ссылку на папку с фото и видео: Google Диск, Яндекс.Диск, облако",
    type: "url",
    placeholder: "https://disk.yandex.ru/...",
  },
  { kind: "files" },

  { kind: "section", num: 7, title: "Конкуренты" },
  {
    kind: "textarea",
    name: "competitors",
    maxLength: 1000,
    label: "Ссылки на конкурентов (2–3 шт.)",
    hint: "Укажите тех, кто уже рекламируется или на кого вы хотите быть похожи",
    rows: 3,
    placeholder: "https://vk.com/competitor1\nhttps://vk.com/competitor2",
  },

  { kind: "section", num: 8, title: "Дополнительно" },
  {
    kind: "textarea",
    name: "extra",
    maxLength: 2000,
    label: "Есть ли что-то ещё, что важно учесть?",
    hint: "Сезонность, ограничения, пожелания к фото и видео, особенности бизнеса…",
    rows: 4,
    placeholder: "Любая дополнительная информация, которая поможет в работе",
  },
];

export default function BriefCommunity() {
  const { telegram } = siteContacts();
  return (
    <div className="bf">
      <a className="bf-skip" href="#bf-main">
        Перейти к форме
      </a>

      <header className="bf-header">
        <div className="bf-header__inner">
          <Link className="bf-brand" href="/">
            VK Ads <span className="bf-brand__dot">Auto</span>
          </Link>
          <Link className="bf-header__back" href="/">
            На главную
          </Link>
        </div>
      </header>

      <main id="bf-main">
        <div className="bf-hero">
          <div className="bf-hero__badge">Анкета для бизнеса</div>
          <h1 className="bf-hero__title">Реклама ВКонтакте для вашего бизнеса</h1>
          <p className="bf-hero__sub">
            Расскажите о продукте и о том, кого хотите привлечь: по этим ответам мы настроим
            рекламу. Поля со звёздочкой обязательны, остальное можно пропустить.
          </p>
          <SwitchForm href="/brief-individual.html">
            Реклама не для бизнеса? Откройте анкету для частных лиц
          </SwitchForm>
        </div>

        <div className="bf-container">
          <BriefForm
            variant="community"
            rows={ROWS}
            contactUrl={telegram ? `https://t.me/${telegram}` : null}
            footer="После отправки покажем, что будет дальше и как войти в личный кабинет."
          />
        </div>
      </main>
    </div>
  );
}
