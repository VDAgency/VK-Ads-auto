import Link from "next/link";

import { PageHead, SitePage } from "@/components/site/SitePage";
import { StartBlock } from "@/components/site/StartBlock";
import { legalPublished } from "@/lib/legal";
import { PRICE_FROM, publicPage } from "@/lib/site";

export const metadata = publicPage(
  "/kak-rabotaem",
  "Как работаем и как платить",
  "Шаги от анкеты до запуска рекламы ВКонтакте, из чего складывается цена, как проходит оплата по счёту и что делать, если вы передумали.",
);

const STEPS = [
  {
    title: "Вы заполняете анкету",
    text: "Рассказываете своими словами, что рекламируем и кого хотите привлечь. После отправки открывается личный кабинет.",
  },
  {
    title: "Мы готовим рекламу",
    text: "Сервис переносит ответы в настройки. Если чего-то не хватает, специалист спросит.",
  },
  {
    title: "Согласуем цену, вы оплачиваете",
    text: "Специалист называет сумму до начала работы и присылает счёт. Без вашего согласия ничего не списывается.",
  },
  {
    title: "Специалист проверяет и запускает",
    text: "Человек ещё раз смотрит настройки и объявление. Потом объявление проверяет ВКонтакте, и начинаются показы.",
  },
  {
    title: "Вы следите за результатом",
    text: "В личном кабинете видно, идёт ли реклама, сколько было показов и кликов и какой результат.",
  },
];

export default function HowWeWork() {
  return (
    <SitePage current="/kak-rabotaem">
      <PageHead title="Как мы работаем">
        Пять шагов от анкеты до работающей рекламы, а ниже всё о деньгах: за что вы платите, как и
        что делать, если передумали.
      </PageHead>

      <section className="lp-section st-tight">
        <div className="lp-container">
          <ol className="lp-steps">
            {STEPS.map((step, index) => (
              <li className="lp-step" key={step.title}>
                <span className="lp-step__num" aria-hidden="true">
                  {index + 1}
                </span>
                <div>
                  <h2 className="st-step__title">{step.title}</h2>
                  <p>{step.text}</p>
                </div>
              </li>
            ))}
          </ol>
        </div>
      </section>

      <section className="lp-section lp-section--sunk" id="cena">
        <div className="lp-container">
          <div className="lp-head">
            <h2>Из чего складывается цена</h2>
            <p className="lp-sub">Вы платите за две разные вещи, и мы их не смешиваем.</p>
          </div>
          <div className="st-split">
            <div>
              <h3>Работа специалиста: {PRICE_FROM}</h3>
              <p>
                Настройка, проверка и запуск рекламы. Точная сумма зависит от того, какую услугу вы
                выбрали и сколько в ней работы. Специалист называет её до начала, после анкеты.
              </p>
            </div>
            <div>
              <h3>Рекламный бюджет</h3>
              <p>
                Деньги, за которые ВКонтакте показывает вашу рекламу. Их размер выбираете вы, в
                анкете. Они идут в рекламный кабинет и тратятся только на показы.
              </p>
            </div>
          </div>
        </div>
      </section>

      <section className="lp-section" id="oplata">
        <div className="lp-container st-prose">
          <h2>Как проходит оплата</h2>
          <p>
            По счёту от индивидуального предпринимателя. Счёт присылает специалист, когда вы
            договорились об услуге и сумме.
          </p>
          <p>
            Оплаты на самом сайте нет. Данные банковской карты мы здесь не спрашиваем: если такую
            просьбу прислали от нашего имени, не отвечайте и напишите нам на странице{" "}
            <Link href="/kontakty">«Контакты»</Link>.
          </p>
          <p>
            Если вы платите от организации, реквизиты для документов можно заполнить в личном
            кабинете.
          </p>
        </div>
      </section>

      <section className="lp-section lp-section--sunk" id="otkaz">
        <div className="lp-container st-prose">
          <h2>Если вы передумали</h2>
          {legalPublished() ? (
            <>
              <p>
                Отказаться от услуги можно в любой момент, причину объяснять не нужно. Напишите
                специалисту.
              </p>
              <ul className="st-list">
                <li>
                  <strong>Работа ещё не начата.</strong> Вернём оплату за неё полностью.
                </li>
                <li>
                  <strong>Часть работы сделана.</strong> Вычтем то, что уже фактически потрачено на
                  вашу рекламу, остальное вернём. Расчёт покажем.
                </li>
                <li>
                  <strong>Реклама уже идёт.</strong> Остановим показы. Деньги, которые ВКонтакте уже
                  списал за показы, вернуть нельзя. Остаток бюджета возвращается по правилам
                  рекламной площадки.
                </li>
              </ul>
              <p>
                Подробнее: <Link href="/vozvrat">отказ и возврат</Link>,{" "}
                <Link href="/oferta">оферта</Link>.
              </p>
            </>
          ) : (
            <p>Напишите специалисту: остановим рекламу и обсудим расчёт.</p>
          )}
        </div>
      </section>

      <StartBlock />
    </SitePage>
  );
}
