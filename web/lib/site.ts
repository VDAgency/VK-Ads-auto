import type { Metadata } from "next";

export const SITE_URL = "https://vk-ads-auto.ru";
export const SITE_NAME = "VK Ads Auto";

/** Имя, опыт и цену назвала сама специалист: менять только с её слов. */
export const SPECIALIST_NAME = "Анастасия Жук";
export const SPECIALIST_EXPERIENCE = "Более 8 лет в таргете и маркетинге";
export const PRICE_FROM = "от 40\u00a0000\u00a0₽";

export const REVIEWS_CHANNEL = "https://t.me/zhuk_nastya_otzyvy";

/** Разделы сайта: шапка, подвал и карта сайта берут их отсюда. */
export const SITE_NAV = [
  { href: "/uslugi", label: "Услуги" },
  { href: "/keisy", label: "Кейсы" },
  { href: "/ob-agentstve", label: "Об агентстве" },
  { href: "/kak-rabotaem", label: "Как работаем" },
  { href: "/kontakty", label: "Контакты" },
];

/**
 * Метаданные публичной страницы. Корневой layout закрывает всё от поиска, поэтому
 * индексируется только то, что явно вызвало эту функцию: новая личная страница не
 * попадёт в поиск по забывчивости.
 */
export function publicPage(path: string, title: string, description: string): Metadata {
  const url = path === "/" ? SITE_URL : `${SITE_URL}${path}`;
  const fullTitle = `${title} | ${SITE_NAME}`;
  return {
    title: fullTitle,
    description,
    alternates: { canonical: url },
    robots: { index: true, follow: true },
    openGraph: {
      type: "website",
      locale: "ru_RU",
      siteName: SITE_NAME,
      title: fullTitle,
      description,
      url,
      images: [{ url: `${SITE_URL}/og.png`, width: 1200, height: 630, alt: SITE_NAME }],
    },
    twitter: { card: "summary_large_image" },
  };
}

/**
 * Контакты. Telegram специалиста открыт на её странице, поэтому есть значение по
 * умолчанию; телефон и почта появляются, только когда заданы при сборке.
 */
export function siteContacts(env: Record<string, string | undefined> = process.env) {
  return {
    telegram: env.SITE_CONTACT_TELEGRAM?.trim().replace(/^@/, "") || "Zhuknastya",
    phone: env.SITE_CONTACT_PHONE?.trim() || null,
    email: env.SITE_CONTACT_EMAIL?.trim() || null,
  };
}
