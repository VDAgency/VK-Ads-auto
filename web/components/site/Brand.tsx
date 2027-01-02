import Link from "next/link";

export function Brand({ footer = false }: { footer?: boolean }) {
  return (
    <Link className={footer ? "lp-brand lp-brand--footer" : "lp-brand"} href="/">
      VK Ads <span className="lp-brand__dot">Auto</span>
    </Link>
  );
}
