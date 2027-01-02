export function Pager({
  page,
  pages,
  hash,
}: {
  page: number;
  pages: number;
  hash: (page: number) => string;
}) {
  if (pages <= 1) return null;
  return (
    <nav className="adm-pager" aria-label="Страницы списка">
      {page > 1 ? (
        <a className="btn" href={hash(page - 1)}>
          Назад
        </a>
      ) : null}
      <span>
        Страница {page} из {pages}
      </span>
      {page < pages ? (
        <a className="btn" href={hash(page + 1)}>
          Дальше
        </a>
      ) : null}
    </nav>
  );
}
