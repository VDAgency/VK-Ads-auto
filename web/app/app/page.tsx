import { MiniApp } from "@/components/client/MiniApp";
import { siteContacts } from "@/lib/site";

import "../cabinet/cabinet.css";

export default function MiniAppPage() {
  const { telegram } = siteContacts();
  return <MiniApp contactUrl={telegram ? `https://t.me/${telegram}` : null} />;
}
