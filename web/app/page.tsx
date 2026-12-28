import type { Metadata } from "next";
import Link from "next/link";

import { LoginModal } from "@/components/LoginModal";
import { ScrollReveal } from "@/components/ScrollReveal";
import { legalEntity } from "@/lib/legal";

import "./landing.css";

export const metadata: Metadata = {
  title: "Реклама ВКонтакте для новых подписчиков — Ads·auto",
  description:
    "Ответьте на простые вопросы анкеты — мы сами настроим рекламу ВКонтакте, специалист проверит её и запустит. Как идёт реклама, видно в личном кабинете.",
};

/**
 * Специалист, который проверяет и запускает рекламу. Ссылки — только на
 * материалы, которые прислала сама Анастасия: выдумывать цифры и отзывы нельзя
 * (PRODUCT.md → Evidence on Hand). Фото пока нет — блок держится на имени и
 * ссылках, без заглушки-аватара. Канал ведут об учениках курса, а не о клиентах
 * сервиса, поэтому подпись говорит об этом прямо.
 */
const SPECIALIST = {
  name: "Анастасия Жук",
  role: "Таргетолог",
  links: [
    {
      href: "https://vk.ru/@target_vk_zhuk-moi-keisy",
      title: "Кейсы в разных нишах",
      where: "Статья ВКонтакте",
    },
    {
      href: "https://t.me/zhuk_nastya_otzyvy",
      title: "Отзывы учеников её курса",
      where: "Канал в Telegram, курс для таргетологов",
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
    a: "Нет. Мы сами всё создадим и настроим, вам ничего регистрировать не нужно. Если всё же хотите сделать это сами, ниже есть простая пошаговая инструкция.",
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
    q: "Кто следит за рекламой?",
    a: "Настройки готовит сервис, а перед запуском всё проверяет живой специалист. Решение о запуске принимает человек.",
  },
  {
    q: "Где посмотреть, как работает реклама?",
    a: "В личном кабинете. Там видно, идёт ли реклама, сколько было показов и кликов и какой результат. Войти можно по паролю или по ссылке, которая придёт на почту.",
  },
];

function ExternalIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true">
      <path
        d="M14 5h5v5M19 5l-8 8M18 14v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h4"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export default function Landing() {
  const entity = legalEntity();

  return (
    <>
      <a className="skip-link" href="#main">
        Перейти к содержимому
      </a>

      <header className="lp-header">
        <div className="lp-container lp-header__inner">
          <Link className="lp-brand" href="/">
            Ads<span className="lp-brand__dot">·</span>auto
          </Link>
          <nav className="lp-nav" aria-label="Основная навигация">
            <a className="lp-nav__link" href="#how">
              Как это работает
            </a>
            <a className="lp-nav__link" href="#faq">
              Вопросы
            </a>
            <a className="lp-nav__login" href="/cabinet.html" data-open-login>
              Вход
            </a>
            <a className="btn btn--primary lp-nav__cta" href="#start">
              Заполнить анкету
            </a>
          </nav>
        </div>
      </header>

      <main id="main">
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
          </div>
        </section>

        <section className="lp-section lp-section--sunk">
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

        <section className="lp-section" id="specialist">
          <div className="lp-container lp-person reveal">
            <div className="lp-person__copy">
              <span className="lp-kicker">Кто проверяет рекламу</span>
              <h2>
                {SPECIALIST.name}
                <span className="lp-person__role">{SPECIALIST.role}</span>
              </h2>
              <p>
                Каждую рекламу перед запуском смотрит живой специалист: проверяет, что всё настроено
                правильно, при необходимости поправляет и только потом запускает.
              </p>
            </div>

            <ul className="lp-person__links">
              {SPECIALIST.links.map((link) => (
                <li key={link.href}>
                  <a
                    className="lp-person__link"
                    href={link.href}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    <span>
                      <strong>{link.title}</strong>
                      <small>{link.where}</small>
                    </span>
                    <ExternalIcon />
                    <span className="sr-only"> (откроется в новой вкладке)</span>
                  </a>
                </li>
              ))}
            </ul>
          </div>
        </section>

        <section className="lp-section lp-section--sunk" id="faq">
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

        <section className="lp-final" id="start">
          <div className="lp-container">
            <div className="lp-final__card reveal">
              <h2>С чего начнём?</h2>
              <p>Понадобятся ссылка на то, что вы хотите рекламировать, ваши контакты и ИНН.</p>
              <div className="lp-final__row">
                <a className="btn btn--primary lp-cta" href="/brief-individual.html">
                  <span>
                    Я частное лицо
                    <small>Личная страница или сообщество</small>
                  </span>
                </a>
                <a className="btn lp-cta" href="/brief-community.html">
                  <span>
                    У меня бизнес
                    <small>ИП, ООО, самозанятый</small>
                  </span>
                </a>
              </div>
              <p className="lp-final__note">
                Хотите сами создать рекламный кабинет ВКонтакте?{" "}
                <a href="/instrukciya-vk-cabinet.html">Вот простая инструкция</a>.
              </p>
            </div>
          </div>
        </section>
      </main>

      <footer className="lp-footer">
        <div className="lp-container lp-footer__inner">
          <Link className="lp-brand lp-brand--footer" href="/">
            Ads<span className="lp-brand__dot">·</span>auto
          </Link>
          <nav className="lp-footer__links" aria-label="Ссылки в подвале">
            <a href="/brief-individual.html">Реклама для частных лиц</a>
            <a href="/brief-community.html">Реклама для бизнеса</a>
            <a href="/instrukciya-vk-cabinet.html">Как создать кабинет</a>
            <a href="#faq">Вопросы</a>
            <a href="/admin.html">Вход для администратора</a>
          </nav>
        </div>
        <div className="lp-container lp-footer__legal">
          <p>Независимый сервис. Не связан с компанией VK и не является её продуктом.</p>
          {entity ? (
            <p className="lp-footer__entity">
              {entity.name} ·{" "}
              <span className="lp-footer__inn">
                ИНН <span className="lp-footer__mono">{entity.inn}</span>
              </span>
            </p>
          ) : null}
        </div>
      </footer>

      <LoginModal />
      <ScrollReveal />
    </>
  );
}
