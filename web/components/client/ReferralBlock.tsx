"use client";

import { useState } from "react";

/** Реферальная ссылка: показать и скопировать. */
export function ReferralBlock({ url }: { url: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
    } catch {
      // Буфер может быть недоступен — ссылка остаётся видимой и выделяемой.
      return;
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }

  return (
    <section className="cab-card" aria-labelledby="ref-title" data-tour="client-referral">
      <h2 id="ref-title">Пригласите знакомого и получите скидку</h2>
      <p className="cab-card__sub">
        Отправьте эту ссылку знакомому. Когда он заполнит анкету, мы это увидим и учтём скидку.
      </p>
      <div className="cab-copy">
        <input
          id="referral-url"
          name="referral_url"
          className="cab-copy__field"
          value={url}
          readOnly
          aria-label="Ваша реферальная ссылка"
        />
        <button className="btn btn--primary" type="button" onClick={() => void copy()}>
          {copied ? "Скопировано" : "Скопировать"}
        </button>
      </div>
      <p className="cab-copy__status" role="status">
        {copied ? "Ссылка скопирована в буфер обмена." : ""}
      </p>
    </section>
  );
}
