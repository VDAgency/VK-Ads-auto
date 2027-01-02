import Link from "next/link";

import { BackLink } from "@/components/BackLink";
import { SitePage } from "@/components/site/SitePage";
import { publicPage } from "@/lib/site";

import "./instrukciya.css";

export const metadata = publicPage(
  "/instrukciya-vk-cabinet",
  "Как создать рекламный кабинет ВКонтакте",
  "Пошаговая инструкция: как самому зарегистрировать рекламный кабинет на ads.vk.ru и какой тип аккаунта выбрать.",
);

export default function InstrukciyaVkCabinet() {
  return (
    <SitePage current="/instrukciya-vk-cabinet">
      <div className="wrap">
        <h1>Как создать рекламный кабинет ВКонтакте</h1>
        <p className="lead">
          Рекламный кабинет поможем подключить или заведём вместе с вами. Эта инструкция для тех,
          кто хочет завести его самостоятельно, например чтобы иметь к нему прямой доступ. Шаги ниже
          проведут вас через регистрацию.
        </p>

        <div className="callout">
          <b>Коротко:</b> зайдите на ads.vk.ru → войдите через почту → создайте новый рекламный
          кабинет (тип «Рекламодатель», физическое или юридическое лицо, валюта — рубль). На этом
          регистрация закончена.
        </div>

        <div className="steps">
          <div className="step">
            <h2>Откройте сайт VK Реклама</h2>
            <p>
              Перейдите на <code>https://ads.vk.ru/</code> в браузере компьютера.
            </p>
            <p className="note">
              Регистрировать рекламный кабинет удобнее с компьютера, а не с телефона.
            </p>
          </div>

          <div className="step">
            <h2>Если вы уже где-то авторизованы — выйдите</h2>
            <p>
              Если в правом верхнем углу видно чужой профиль или другой аккаунт — нажмите «Выйти».
              Так рекламный кабинет точно появится на нужном аккаунте.
            </p>
          </div>

          <div className="step">
            <h2>Нажмите «Перейти в кабинет»</h2>
            <p>Кнопка входа в рекламный кабинет — в правом верхнем углу страницы.</p>
          </div>

          <div className="step">
            <h2>Войдите через почту</h2>
            <p>
              В окне VK ID выберите вход <b>через почту</b> (Mail). Важно: в этом браузере вы должны
              быть залогинены именно в той почте, которую хотите привязать к рекламному кабинету.
            </p>
            <div className="mock">
              <div className="mock__bar">
                <b>VK ID</b> · Вход в VK Реклама
              </div>
              <div className="mock__body">
                <div className="radio">
                  <span className="dot"></span> Телефон
                </div>
                <div className="radio on">
                  <span className="dot"></span> Почта{" "}
                  <span className="tag">выберите этот способ</span>
                </div>
              </div>
            </div>
          </div>

          <div className="step">
            <h2>Создайте новый рекламный кабинет</h2>
            <p>
              Если рекламного кабинета ещё нет — VK Реклама предложит его создать. Нажмите «Создать
              кабинет».
            </p>
          </div>

          <div className="step">
            <h2>Выберите тип аккаунта</h2>
            <p>На экране «Регистрация кабинета» укажите:</p>
            <div className="mock">
              <div className="mock__bar">Регистрация кабинета</div>
              <div className="mock__body">
                <div className="sidewords">Тип аккаунта</div>
                <div className="radio on">
                  <span className="dot"></span> Рекламодатель <span className="tag">выбрать</span>
                </div>
                <div className="radio">
                  <span className="dot"></span> Агентство
                </div>
                <div className="field-hint">
                  Страна — <b>Россия</b>, валюта — <b>Российский рубль (RUB)</b>.
                </div>
                <div className="sidewords" style={{ marginTop: 14 }}>
                  Тип лица
                </div>
                <div className="radio on">
                  <span className="dot"></span> Физическое лицо <span className="tag">или</span>
                </div>
                <div className="radio">
                  <span className="dot"></span> Юридическое лицо
                </div>
              </div>
            </div>
            <p className="note">
              Выберите «Физическое лицо», если реклама от вас лично, или «Юридическое лицо» для
              ИП/компании. Затем подтвердите создание рекламного кабинета.
            </p>
          </div>
        </div>

        <div className="callout">
          Не получается создать рекламный кабинет? <Link href="/kontakty">Напишите нам</Link>,
          подскажем.
        </div>

        <BackLink className="backlink">← Вернуться к анкете</BackLink>
      </div>
    </SitePage>
  );
}
