import { LinkCard } from "@/components/site/LinkCard";
import { ReviewVideos } from "@/components/site/ReviewVideos";
import { PageHead, SitePage } from "@/components/site/SitePage";
import { StartBlock } from "@/components/site/StartBlock";
import { CASES, CASES_ARTICLE, casesPublished } from "@/lib/cases";
import { publicPage, REVIEWS_CHANNEL } from "@/lib/site";

export const metadata = publicPage(
  "/keisy",
  casesPublished() ? "Кейсы: реклама ВКонтакте с цифрами" : "Кейсы и отзывы",
  casesPublished()
    ? "Реклама ВКонтакте, которую вела Анастасия Жук: задача, что сделали, сколько потратили и что получили. С оговорками и ссылками на источник."
    : "Статья Анастасии Жук о её рекламных кампаниях и отзывы учеников её курса для таргетологов.",
);

export default function Cases() {
  return (
    <SitePage current="/keisy">
      {casesPublished() ? (
        <>
          <PageHead title="Кейсы">
            Реклама ВКонтакте, которую вела Анастасия Жук. Цифры взяты из её опубликованных статей,
            под каждым кейсом есть ссылка на источник. Это прошлые результаты, а не обещание: у вас
            могут быть другие.
          </PageHead>
          <div className="lp-container st-rows">
            {CASES.map((item) => (
              <article className="st-row" id={item.id} key={item.id}>
                <div className="st-row__head">
                  <h2>{item.title}</h2>
                  <p>Опубликован: {item.published}</p>
                </div>
                <div className="st-case">
                  <p>
                    <strong>Задача.</strong> {item.task}
                  </p>
                  <p>
                    <strong>Что сделали.</strong> {item.done}
                  </p>
                  <dl className="st-figures">
                    {item.figures.map((figure) => (
                      <div key={figure.label}>
                        <dt>{figure.label}</dt>
                        <dd>{figure.value}</dd>
                      </div>
                    ))}
                  </dl>
                  <p className="st-case__limits">
                    <strong>Важно.</strong> {item.limits}
                  </p>
                  <p>
                    <a href={item.source} target="_blank" rel="noopener noreferrer">
                      Читать кейс ВКонтакте
                      <span className="sr-only">: {item.title} (откроется в новой вкладке)</span>
                    </a>
                  </p>
                </div>
              </article>
            ))}
          </div>
        </>
      ) : (
        <>
          <PageHead title="Кейсы и отзывы">
            О рекламе, которую вела Анастасия Жук, она рассказывает в своей статье: какие были
            задачи и что получилось. Это прошлые результаты, а не обещание: у вас могут быть другие.
          </PageHead>
          <div className="lp-container st-after-head">
            <div className="st-single">
              <LinkCard
                href={CASES_ARTICLE}
                title="Кейсы в разных нишах"
                note="Статья Анастасии ВКонтакте"
              />
            </div>
          </div>
        </>
      )}

      <section className="lp-section lp-section--sunk" id="otzyvy">
        <div className="lp-container">
          <div className="lp-head">
            <h2>Отзывы учеников</h2>
            <p className="lp-sub">
              Анастасия ещё и обучает таргетологов. Это отзывы о её курсе, а не о настройке рекламы
              для клиентов.
            </p>
          </div>
          <ReviewVideos />
          <div className="st-single">
            <LinkCard
              href={REVIEWS_CHANNEL}
              title="Больше отзывов в Telegram-канале"
              note="Отзывы и результаты учеников курса"
            />
          </div>
        </div>
      </section>

      <StartBlock />
    </SitePage>
  );
}
