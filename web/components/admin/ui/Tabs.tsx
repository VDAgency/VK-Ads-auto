// Вкладки со своими адресами: это ссылки, а не `role="tab"`, поэтому работают «назад»,
// открытие в новой вкладке и обычный обход с клавиатуры.

export type TabLink = { key: string; label: string; href: string; alert?: boolean };

export function Tabs({
  items,
  active,
  label,
  tour,
}: {
  items: TabLink[];
  active: string;
  label: string;
  tour: string;
}) {
  return (
    <nav className="adm-tabs" aria-label={label} data-tour={tour}>
      {items.map((item) => (
        <a
          key={item.key}
          href={item.href}
          className={item.key === active ? "adm-tabs__link is-active" : "adm-tabs__link"}
          aria-current={item.key === active ? "page" : undefined}
          data-tour={`${tour}-${item.key}`}
        >
          {item.label}
          {item.alert ? (
            <span className="adm-tabs__alert">
              <span className="visually-hidden">, требует внимания</span>
            </span>
          ) : null}
        </a>
      ))}
    </nav>
  );
}
