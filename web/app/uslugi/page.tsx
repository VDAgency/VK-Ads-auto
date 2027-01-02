import Link from "next/link";

import { PageHead, SitePage } from "@/components/site/SitePage";
import { StartBlock } from "@/components/site/StartBlock";
import { ALWAYS_INCLUDED, SERVICES } from "@/lib/services";
import { PRICE_FROM, publicPage } from "@/lib/site";

export const metadata = publicPage(
  "/uslugi",
  "Услуги: реклама ВКонтакте",
  "Подписчики, сообщения и заявки из ВКонтакте, продвижение записей, создание рекламного кабинета. Кому подойдёт, что делаем мы и что нужно от вас.",
);

export default function Services() {
  return (
    <SitePage current="/uslugi">
      <PageHead title="Что мы делаем">
        Настраиваем и запускаем рекламу ВКонтакте. Выберите, какой результат вам нужен: для каждой
        услуги написано, кому она подойдёт, что делаем мы и что понадобится от вас. Работа
        специалиста стоит {PRICE_FROM}, рекламный бюджет оплачивается отдельно:{" "}
        <Link href="/kak-rabotaem#cena">из чего складывается цена</Link>.
      </PageHead>

      <nav className="lp-container st-index" aria-label="Список услуг">
        <ul>
          {SERVICES.map((service) => (
            <li key={service.id}>
              <a href={`#${service.id}`}>{service.title}</a>
            </li>
          ))}
        </ul>
      </nav>

      <div className="lp-container st-rows">
        {SERVICES.map((service) => (
          <section className="st-row" id={service.id} key={service.id}>
            <div className="st-row__head">
              <h2>{service.title}</h2>
            </div>
            <dl className="st-facts">
              <div>
                <dt>Кому подойдёт</dt>
                <dd>{service.forWhom}</dd>
              </div>
              <div>
                <dt>Что делаем мы</dt>
                <dd>
                  <ul>
                    {service.weDo.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </dd>
              </div>
              <div>
                <dt>Что вы получите</dt>
                <dd>{service.youGet}</dd>
              </div>
              <div>
                <dt>Что нужно от вас</dt>
                <dd>
                  <ul>
                    {service.fromYou.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </dd>
              </div>
              <div>
                <dt>Сколько это занимает</dt>
                <dd>{service.timing}</dd>
              </div>
            </dl>
          </section>
        ))}
      </div>

      <section className="lp-section lp-section--sunk">
        <div className="lp-container">
          <div className="lp-head">
            <h2>Что есть в каждой услуге</h2>
          </div>
          <dl className="st-pairs">
            {ALWAYS_INCLUDED.map((item) => (
              <div key={item.title}>
                <dt>{item.title}</dt>
                <dd>{item.text}</dd>
              </div>
            ))}
          </dl>
        </div>
      </section>

      <StartBlock />
    </SitePage>
  );
}
