"""Разбор HTML страниц kotbot и VK стандартной библиотекой.

Страницы читаем снимком разметки, а разбираем чистыми функциями: так формы
проверяются тестами на фикстурах, без браузера и сети.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser

_VOID_TAGS = frozenset(
    [
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    ]
)


@dataclass(slots=True)
class Node:
    """Элемент разметки: тег, атрибуты и содержимое по порядку."""

    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Node | str] = field(default_factory=list)

    def has_class(self, name: str) -> bool:
        return name in self.attrs.get("class", "").split()

    def walk(self, skip_class: str = "") -> Iterator[Node]:
        """Все вложенные элементы по порядку; ветки с классом `skip_class` пропускаем."""
        for child in self.children:
            if isinstance(child, str) or (skip_class and child.has_class(skip_class)):
                continue
            yield child
            yield from child.walk(skip_class)

    def by_class(self, name: str, skip_class: str = "") -> list[Node]:
        return [node for node in self.walk(skip_class) if node.has_class(name)]

    def text(self) -> str:
        """Текст элемента; `<br>` превращается в перевод строки."""
        if self.tag == "br":
            return "\n"
        return "".join(child if isinstance(child, str) else child.text() for child in self.children)


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("")
        self._open = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, {name: value or "" for name, value in attrs})
        self._open[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self._open.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self._open.pop()

    def handle_endtag(self, tag: str) -> None:
        # Лишний закрывающий тег игнорируем, незакрытые внутри закрываем вместе с внешним.
        for index in range(len(self._open) - 1, 0, -1):
            if self._open[index].tag == tag:
                del self._open[index:]
                return

    def handle_data(self, data: str) -> None:
        self._open[-1].children.append(data)


def parse_html(html: str) -> Node:
    """Разобрать HTML в дерево элементов."""
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    return builder.root


def squash(text: str) -> str:
    """Схлопнуть пробелы и переводы строк, чтобы сравнивать тексты."""
    return " ".join(text.split())
