import { LinkCard } from "@/components/site/LinkCard";
import { PageHead, SitePage } from "@/components/site/SitePage";
import { SpecialistPhoto } from "@/components/site/SpecialistPhoto";
import { StartBlock } from "@/components/site/StartBlock";
import { casesPublished } from "@/lib/cases";
import { legalEntity } from "@/lib/legal";
import { publicPage, SPECIALIST_EXPERIENCE, SPECIALIST_NAME } from "@/lib/site";

export const metadata = publicPage(
  "/ob-agentstve",
  "Об агентстве",
  "Кто ведёт рекламу, что делает сервис, а что человек. VK Ads Auto: реклама ВКонтакте под контролем специалиста.",
);

const SPLIT = [
  {
    title: "Что делает сервис",
    items: [
      "принимает вашу анкету и открывает личный кабинет",
      "переносит ответы в настройки рекламы",
      "собирает статистику и показывает её вам",
    ],
  },
  {
    title: "Что делает человек",
    items: [
      "проверяет настройки и объявление перед запуском",
      "поправляет то, что вы просите изменить",
      "решает, когда рекламу можно запускать",
      "отвечает на ваши вопросы",
    ],
  },
];

export default function About() {
  const entity = legalEntity();

  return (
    <SitePage current="/ob-agentstve">
      <PageHead title="Об агентстве">
        VK Ads Auto настраивает и запускает рекламу ВКонтакте для частных лиц и бизнеса. Рутину
        берёт на себя сервис, а за каждый запуск отвечает живой специалист.
      </PageHead>

      <section className="lp-section st-tight">
        <div className="lp-container lp-person lp-person--photo">
          <SpecialistPhoto />
          <div className="lp-person__copy">
            <h2>
              {SPECIALIST_NAME}
              <span className="lp-person__role">Таргетолог, проверяет и запускает рекламу</span>
            </h2>
            <p>
              {SPECIALIST_EXPERIENCE}. Ведёт рекламу ВКонтакте и обучает этому других таргетологов.
              {casesPublished()
                ? " Работала с салоном красоты, школой танцев, модельным агентством, онлайн-курсами и брендом одежды: что получилось, описано в кейсах с цифрами и оговорками."
                : null}
            </p>
          </div>
          <div className="lp-person__links">
            {casesPublished() ? (
              <LinkCard href="/keisy" title="Кейсы" note="Реклама ВКонтакте с цифрами" />
            ) : (
              <LinkCard href="/keisy" title="Кейсы и отзывы" note="Статья и отзывы учеников" />
            )}
            <LinkCard
              href="https://vk.ru/target_vk_zhuk"
              title="Сообщество ВКонтакте"
              note="Анастасия пишет о рекламе и обучении"
            />
          </div>
        </div>
      </section>

      <section className="lp-section lp-section--sunk">
        <div className="lp-container">
          <div className="lp-head">
            <h2>Кто за что отвечает</h2>
          </div>
          <div className="st-split">
            {SPLIT.map((side) => (
              <div key={side.title}>
                <h3>{side.title}</h3>
                <ul className="st-list">
                  {side.items.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="lp-section">
        <div className="lp-container st-prose">
          <h2>Чего мы не обещаем</h2>
          <p>
            Мы не называем заранее точное число подписчиков, сообщений или заявок. Результат зависит
            от темы, объявления, бюджета и от того, что люди видят на вашей странице. Если реклама
            вам сейчас не поможет, лучше узнать это до оплаты: спросите специалиста.
          </p>
          <p>
            VK Ads Auto: независимый сервис. Мы работаем с рекламной площадкой ВКонтакте, но не
            являемся её подразделением.
          </p>
        </div>
      </section>

      {entity ? (
        <section className="lp-section lp-section--sunk" id="rekvizity">
          <div className="lp-container">
            <div className="lp-head">
              <h2>С кем вы заключаете договор</h2>
              <p className="lp-sub">
                Услуги оказывает и счёт выставляет индивидуальный предприниматель. Рекламу проверяет
                и запускает специалист Анастасия Жук.
              </p>
            </div>
            <dl className="st-pairs">
              <div>
                <dt>Исполнитель</dt>
                <dd>{entity.name}</dd>
              </div>
              <div>
                <dt>ИНН</dt>
                <dd>{entity.inn}</dd>
              </div>
              <div>
                <dt>ОГРНИП</dt>
                <dd>{entity.ogrnip}</dd>
              </div>
              <div>
                <dt>Адрес</dt>
                <dd>{entity.address}</dd>
              </div>
            </dl>
          </div>
        </section>
      ) : null}

      <StartBlock />
    </SitePage>
  );
}
