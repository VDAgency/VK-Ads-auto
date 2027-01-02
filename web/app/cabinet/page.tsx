import { CabinetApp } from "@/components/client/CabinetApp";
import { siteContacts } from "@/lib/site";

import "@/components/client/uploads.css";

import "./cabinet.css";

// Серверная обёртка: контакт специалиста задаётся при сборке, в браузере переменных нет.
export default function CabinetPage() {
  const { telegram } = siteContacts();
  return <CabinetApp contactUrl={telegram ? `https://t.me/${telegram}` : null} />;
}
