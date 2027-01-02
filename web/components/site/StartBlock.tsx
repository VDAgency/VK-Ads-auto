/** Две анкеты: этим блоком заканчивается каждая страница сайта. */
export function StartBlock({ reveal = false }: { reveal?: boolean }) {
  return (
    <section className="lp-final" id="start">
      <div className="lp-container">
        <div className={reveal ? "lp-final__card reveal" : "lp-final__card"}>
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
  );
}
