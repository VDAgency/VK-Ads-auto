import Link from "next/link";

import { ScrollReveal } from "@/components/ScrollReveal";
import { LinkCard } from "@/components/site/LinkCard";
import { SitePage } from "@/components/site/SitePage";
import { SpecialistPhoto } from "@/components/site/SpecialistPhoto";
import { StartBlock } from "@/components/site/StartBlock";
import { CASES_ARTICLE, casesPublished } from "@/lib/cases";
import { SERVICES } from "@/lib/services";
import {
  PRICE_FROM,
  publicPage,
  REVIEWS_CHANNEL,
  SPECIALIST_EXPERIENCE,
  SPECIALIST_NAME,
} from "@/lib/site";

export const metadata = publicPage(
  "/",
  "Реклама ВКонтакте для новых подписчиков",
  "Ответьте на простые вопросы анкеты. Мы сами настроим рекламу ВКонтакте, специалист проверит её и запустит. Как идёт реклама, видно в личном кабинете.",
);

/**
 * Специалист, который проверяет и запускает рекламу. Ссылки — только на
 * материалы, которые прислала сама Анастасия: выдумывать цифры и отзывы нельзя
 * (PRODUCT.md → Evidence on Hand). Канал ведут об учениках курса, а не о
 * клиентах сервиса, поэтому подпись говорит об этом прямо.
 */
const SPECIALIST = {
  name: SPECIALIST_NAME,
  role: "Таргетолог",
  links: [
    casesPublished()
      ? { href: "/keisy", title: "Кейсы с цифрами", note: "Реклама ВКонтакте в разных нишах" }
      : { href: CASES_ARTICLE, title: "Кейсы в разных нишах", note: "Статья ВКонтакте" },
    { href: "/ob-agentstve", title: "Об агентстве", note: "Что делает сервис, а что человек" },
    {
      href: REVIEWS_CHANNEL,
      title: "Отзывы учеников её курса",
      note: "Канал в Telegram, курс для таргетологов",
    },
  ],
};

function AnketaCardArt() {
  return (
    <div className="lp-art" aria-hidden="true">
      <div className="lp-art__card lp-art__card--brief">
        <span className="lp-art__label">Анкета</span>
        <ul className="lp-art__rows">
          <li>
            <span className="lp-art__n">01</span>
            <span className="lp-art__bar" style={{ inlineSize: "62%" }} />
          </li>
          <li>
            <span className="lp-art__n">02</span>
            <span className="lp-art__bar" style={{ inlineSize: "84%" }} />
          </li>
          <li>
            <span className="lp-art__n">03</span>
            <span className="lp-art__bar" style={{ inlineSize: "48%" }} />
          </li>
          <li>
            <span className="lp-art__n">04</span>
            <span className="lp-art__bar" style={{ inlineSize: "72%" }} />
          </li>
        </ul>
      </div>

      <div className="lp-art__link">
        <svg viewBox="0 0 24 24" fill="none" width="20" height="20">
          <path
            d="M5 12h14M13 6l6 6-6 6"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      </div>

      <div className="lp-art__card lp-art__card--campaign">
        <span className="lp-art__label">Ваша реклама</span>
        <dl className="lp-art__specs">
          <div>
            <dt>Что получаем</dt>
            <dd>Подписчики</dd>
          </div>
          <div>
            <dt>Кому показываем</dt>
            <dd>Ж, 25–45, Москва</dd>
          </div>
          <div>
            <dt>Бюджет</dt>
            <dd className="lp-art__mono">20 000 ₽</dd>
          </div>
        </dl>
        <span className="badge badge--accent lp-art__status">Реклама идёт</span>
      </div>
    </div>
  );
}

const STEPS = [
  {
    title: "Заполните анкету",
    text: "Простые вопросы о вашем деле и о том, кому показывать рекламу. Отвечаете своими словами, как рассказали бы другу.",
  },
  {
    title: "Мы настраиваем рекламу",
    text: "Сервис переносит ваши ответы в настройки: кому показывать рекламу, в каком городе и сколько тратить.",
  },
  {
    title: "Оплачиваете",
    text: "Условия и способ оплаты специалист согласует с вами лично.",
  },
  {
    title: "Специалист проверяет и запускает",
    text: "Живой человек смотрит рекламу, при необходимости поправляет и запускает. Как идёт реклама, видно в личном кабинете.",
  },
];

const BENEFITS = [
  {
    title: "Не нужно разбираться в рекламе",
    text: "Никаких сложных слов и настроек. Вы просто рассказываете, кого хотите привлечь, остальное делаем мы.",
    wide: true,
  },
  {
    title: "Настройки берём из ваших ответов",
    text: "Кому показывать, где и сколько тратить: сервис переносит это из анкеты.",
    wide: false,
  },
  {
    title: "Легко что-то поменять",
    text: "До запуска можно изменить любой ответ. Просто скажите специалисту, что исправить.",
    wide: false,
  },
  {
    title: "Результат виден вам",
    text: "В личном кабинете видно, идёт ли реклама и какой у неё результат. Не нужно писать и спрашивать, как дела.",
    wide: true,
  },
];

const FAQ = [
  {
    q: "Что нужно, чтобы начать?",
    a: "Ответить на вопросы анкеты. Понадобятся ссылка на то, что вы хотите рекламировать, ваши контакты и ИНН: его требует закон о рекламе. Если есть фото или видео, приложите ссылку на них в анкете.",
  },
  {
    q: "Нужно ли самому создавать рекламный кабинет ВКонтакте?",
    a: "Разбираться в одиночку не придётся: рекламный кабинет поможем подключить или заведём вместе с вами. Если хотите сделать это сами, ниже есть простая пошаговая инструкция.",
  },
  {
    q: "Что можно рекламировать?",
    a: "Например, сообщество или личную страницу ВКонтакте. Цель рекламы вы выбираете в анкете, специалист подскажет, что подойдёт.",
  },
  {
    q: "Что происходит после того, как я заполню анкету?",
    a: "Анкета приходит специалисту, а вам открывается личный кабинет. Сервис переносит ответы в настройки рекламы, специалист согласует с вами оплату, проверяет всё и запускает.",
  },
  {
    q: "Можно ли что-то изменить после отправки?",
    a: "Да, до запуска рекламы. Скажите специалисту, что поменять. Например: «Вместо Москвы поставьте Казань».",
  },
  {
    q: "Сколько это стоит?",
    a: `Работа специалиста стоит ${PRICE_FROM}. Точную сумму он называет до начала. Рекламный бюджет оплачивается отдельно, его вы выбираете сами. Подробнее на странице «Как работаем».`,
  },
  {
    q: "Кто следит за рекламой?",
    a: "Настройки готовит сервис, а перед запуском всё проверяет живой специалист. Решение о запуске принимает человек.",
  },
  {
    q: "Где посмотреть, как работает реклама?",
    a: "В личном кабинете. Там видно, идёт ли реклама, сколько было показов и кликов и какой результат. Войти можно по паролю или по ссылке, которая придёт на почту.",
  },
];

export default function Landing() {
  return (
    <>
      <SitePage current="/">
        <section className="lp-hero">
          <div className="lp-container lp-hero__inner">
            <div className="lp-hero__copy">
              <h1 className="lp-h1">
                Реклама ВКонтакте для новых подписчиков,{" "}
                <span className="lp-h1__accent">без&nbsp;сложных настроек</span>
              </h1>
              <p className="lp-lead">
                Ответьте на простые вопросы о том, что вы хотите рекламировать и кого привлечь. Мы
                сами настроим рекламу, специалист проверит её и запустит.
              </p>

              <div className="lp-cta-row">
                <a className="btn btn--primary lp-cta" href="/brief-individual.html">
                  <span>
                    Заполнить анкету
                    <small>Личная страница или сообщество</small>
                  </span>
                </a>
                <a className="btn lp-cta" href="/brief-community.html">
                  <span>
                    Анкета для бизнеса
                    <small>ИП, ООО, самозанятый</small>
                  </span>
                </a>
              </div>

              <p className="lp-hero__login">
                Уже заполняли анкету?{" "}
                <a href="/cabinet.html" data-open-login>
                  Войти в личный кабинет
                </a>
              </p>
            </div>

            <div className="lp-hero__art">
              <AnketaCardArt />
            </div>
          </div>
        </section>

        <section className="lp-section" id="how">
          <div className="lp-container">
            <div className="lp-head reveal">
              <span className="lp-kicker">Как это работает</span>
              <h2>Четыре простых шага до запуска рекламы</h2>
              <p className="lp-sub">
                Вам не нужно разбираться в рекламном кабинете. Настройки мы берём на себя.
              </p>
            </div>

            <ol className="lp-steps">
              {STEPS.map((step, index) => (
                <li className="lp-step reveal" key={step.title}>
                  <span className="lp-step__num">{String(index + 1).padStart(2, "0")}</span>
                  <div>
                    <h3>{step.title}</h3>
                    <p>{step.text}</p>
                  </div>
                </li>
              ))}
            </ol>
            <p className="st-more reveal">
              <Link href="/kak-rabotaem">Подробнее о шагах, цене и оплате</Link>
            </p>
          </div>
        </section>

        <section className="lp-section lp-section--sunk" id="services">
          <div className="lp-container">
            <div className="lp-head reveal">
              <h2>Что можно заказать</h2>
            </div>
            <ul className="st-menu reveal">
              {SERVICES.map((service) => (
                <li key={service.id}>
                  <Link href={`/uslugi#${service.id}`}>
                    <strong>{service.title}</strong>
                    <span>{service.short}</span>
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        </section>

        <section className="lp-section">
          <div className="lp-container">
            <div className="lp-head reveal">
              <h2>Просто и без сложных настроек</h2>
            </div>

            <div className="lp-bento">
              {BENEFITS.map((item) => (
                <article
                  className={item.wide ? "lp-tile lp-tile--wide reveal" : "lp-tile reveal"}
                  key={item.title}
                >
                  <h3>{item.title}</h3>
                  <p>{item.text}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section className="lp-section lp-section--sunk" id="specialist">
          <div className="lp-container lp-person lp-person--photo reveal">
            <SpecialistPhoto />
            <div className="lp-person__copy">
              <span className="lp-kicker">Кто проверяет рекламу</span>
              <h2>
                {SPECIALIST.name}
                <span className="lp-person__role">{SPECIALIST.role}</span>
              </h2>
              <p>
                {SPECIALIST_EXPERIENCE}. Каждую рекламу перед запуском смотрит живой специалист:
                проверяет, что всё настроено правильно, при необходимости поправляет и только потом
                запускает.
              </p>
            </div>

            <ul className="lp-person__links">
              {SPECIALIST.links.map((link) => (
                <li key={link.href}>
                  <LinkCard {...link} />
                </li>
              ))}
            </ul>
          </div>
        </section>

        <section className="lp-section" id="faq">
          <div className="lp-container lp-container--narrow">
            <div className="lp-head reveal">
              <h2>Частые вопросы</h2>
            </div>

            <div className="lp-faq reveal">
              {FAQ.map((item) => (
                <details className="lp-faq__item" key={item.q}>
                  <summary>
                    <span>{item.q}</span>
                    <svg
                      className="lp-faq__chevron"
                      viewBox="0 0 24 24"
                      width="20"
                      height="20"
                      fill="none"
                      aria-hidden="true"
                    >
                      <path
                        d="m6 9 6 6 6-6"
                        stroke="currentColor"
                        strokeWidth="2"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    </svg>
                  </summary>
                  <p>{item.a}</p>
                </details>
              ))}
            </div>
          </div>
        </section>

        <StartBlock reveal />
      </SitePage>
      <ScrollReveal />
    </>
  );
}
