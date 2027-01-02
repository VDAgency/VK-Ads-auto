import Link from "next/link";

/** Крупная ссылка с подписью. Внешняя открывается в новой вкладке и говорит об этом. */
export function LinkCard({ href, title, note }: { href: string; title: string; note: string }) {
  const external = href.startsWith("http");
  const body = (
    <>
      <span>
        <strong>{title}</strong>
        <small>{note}</small>
      </span>
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" aria-hidden="true">
        <path
          d={
            external
              ? "M14 5h5v5M19 5l-8 8M18 14v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h4"
              : "M5 12h14M13 6l6 6-6 6"
          }
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    </>
  );

  if (href.startsWith("/") && !href.endsWith(".html")) {
    return (
      <Link className="lp-person__link" href={href}>
        {body}
      </Link>
    );
  }
  return (
    <a
      className="lp-person__link"
      href={href}
      {...(external ? { target: "_blank", rel: "noopener noreferrer" } : {})}
    >
      {body}
      {external ? <span className="sr-only"> (откроется в новой вкладке)</span> : null}
    </a>
  );
}
