// Пустой список: что это значит и что делать дальше.

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description?: string;
  action?: { label: string; href: string } | { label: string; onClick: () => void };
}) {
  return (
    <div className="adm-empty">
      <p className="adm-empty__title">{title}</p>
      {description ? <p className="adm-empty__desc">{description}</p> : null}
      {action && "href" in action ? (
        <a className="btn" href={action.href}>
          {action.label}
        </a>
      ) : null}
      {action && "onClick" in action ? (
        <button className="btn" type="button" onClick={action.onClick}>
          {action.label}
        </button>
      ) : null}
    </div>
  );
}
