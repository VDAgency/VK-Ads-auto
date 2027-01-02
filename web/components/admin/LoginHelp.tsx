import Link from "next/link";

import { Dialog } from "./ui/Dialog";

/** Подсказка ко входу: чем входить и где взять пароль. */
export function LoginHelp({ onClose }: { onClose: () => void }) {
  return (
    <Dialog title="Как войти в панель" onClose={onClose}>
      <div className="adm-help">
        <p>
          <strong>Логин</strong> — почта, которую вы привязали к панели, или Telegram ID. Это номер
          аккаунта, например <span className="adm-help__mono">123456789</span>. Телефон и имя
          с&nbsp;@ не подойдут.
        </p>

        <h3 className="adm-help__title">Если пароля ещё нет</h3>
        <ol className="adm-help__steps">
          <li>
            Отправьте боту команду <span className="adm-help__mono">/set_password</span>.
          </li>
          <li>
            Пришлите ему пароль не короче 10 символов. Сообщение с паролем бот сразу удалит из чата.
          </li>
          <li>Бот ответит вашим Telegram ID и ссылкой на эту страницу, логин подставится сам.</li>
        </ol>

        <p className="adm-help__client">
          Вы клиент? <Link href="/?login=1">Войдите в личный кабинет по почте</Link>.
        </p>
      </div>
    </Dialog>
  );
}
