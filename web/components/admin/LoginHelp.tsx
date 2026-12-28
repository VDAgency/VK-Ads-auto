import Link from "next/link";

import { Dialog } from "./ui/Dialog";

/** Подсказка к форме входа: что такое user ID и где взять пароль. */
export function LoginHelp({ onClose }: { onClose: () => void }) {
  return (
    <Dialog title="Как войти в кабинет" onClose={onClose}>
      <div className="adm-help">
        <p>
          <strong>User ID</strong> — это номер вашего аккаунта в Telegram, например{" "}
          <span className="adm-help__mono">123456789</span>. Номер телефона и имя с&nbsp;@ не
          подойдут.
        </p>

        <h3 className="adm-help__title">Как получить user ID и пароль</h3>
        <ol className="adm-help__steps">
          <li>
            Откройте Telegram-бота сервиса и отправьте команду{" "}
            <span className="adm-help__mono">/set_password</span>.
          </li>
          <li>
            Придумайте пароль не короче 10 символов и пришлите его боту. Сообщение с паролем бот
            сразу удалит из чата.
          </li>
          <li>
            Бот ответит вашим user ID и ссылкой на эту страницу. Откройте ссылку: user ID
            подставится сам, останется ввести пароль.
          </li>
        </ol>

        <p>Забыли пароль? Отправьте ту же команду ещё раз и задайте новый.</p>

        <p className="adm-help__client">
          Эта страница и команда только для администраторов сервиса. Если вы клиент,{" "}
          <Link href="/?login=1">войдите по почте</Link>.
        </p>
      </div>
    </Dialog>
  );
}
