import { LinkCard } from "@/components/site/LinkCard";
import { PageHead, SitePage } from "@/components/site/SitePage";
import { StartBlock } from "@/components/site/StartBlock";
import { publicPage, siteContacts } from "@/lib/site";

export const metadata = publicPage(
  "/kontakty",
  "Контакты",
  "Как связаться со специалистом по рекламе ВКонтакте: Telegram и другие способы.",
);

export default function Contacts() {
  const { telegram, phone, email } = siteContacts();

  return (
    <SitePage current="/kontakty">
      <PageHead title="Контакты">
        Отвечает Анастасия Жук, специалист, который проверяет и запускает рекламу.
      </PageHead>

      <section className="lp-section st-tight">
        <div className="lp-container lp-person st-top">
          <div className="lp-person__links">
            <LinkCard href={`https://t.me/${telegram}`} title="Telegram" note={`@${telegram}`} />
            {phone ? (
              <LinkCard href={`tel:${phone.replace(/[^\d+]/g, "")}`} title="Телефон" note={phone} />
            ) : null}
            {email ? <LinkCard href={`mailto:${email}`} title="Почта" note={email} /> : null}
          </div>

          <div className="st-prose">
            <h2>Что написать</h2>
            <p>Чтобы специалист сразу понял задачу, расскажите:</p>
            <ul className="st-list">
              <li>что вы хотите рекламировать, со ссылкой;</li>
              <li>что нужно получить: подписчиков, сообщения или заявки;</li>
              <li>в каком городе показывать рекламу.</li>
            </ul>
            <p>
              Если хотите сразу начать, заполните анкету: она приходит тому же специалисту. Уже
              заполняли?{" "}
              <a href="/cabinet.html" data-open-login>
                Войдите в личный кабинет
              </a>
              .
            </p>
          </div>
        </div>
      </section>

      <StartBlock />
    </SitePage>
  );
}
