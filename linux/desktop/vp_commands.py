"""Local command templates. No terminal reads, evaluation or shell quoting."""

import re
from dataclasses import dataclass

from vp_core import _atomic_setting, _lock_directory, _read_book


# isprintable rejects C0/C1, format and bidi controls, non-ASCII whitespace,
# surrogates and unassigned code points. Also exclude printable blank glyphs
# and default-ignorable marks (including supplementary variation selectors).
_HIDDEN = re.compile('[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164'
                     '\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]')
_PART = re.compile(r'[^{}]+|{{|}}|{([A-Za-z_][A-Za-z_0-9]{0,31})}')
_TOKEN = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}')
_LINES = re.compile('[0-9]{1,6}')


def visible(text, limit):
    return (len(text) <= limit and text.isprintable() and not _HIDDEN.search(text)
            and len(text.encode('utf-16-le')) <= 2 * limit)


def parts(template):
    pos = 0
    while pos < len(template):
        match = _PART.match(template, pos)
        if not match:
            raise ValueError('Проверьте скобки и имена параметров')
        text = match[0]
        yield text[:1] if text in ('{{', '}}') else text, match[1]
        pos = match.end()


@dataclass(frozen=True)
class Command:
    group: str
    title: str
    template: str
    favorite: bool = False

    def __post_init__(self):
        for name, value, limit in [('Папка', self.group, 48), ('Название', self.title, 80),
                                   ('Шаблон', self.template, 1024)]:
            if not value.strip() or not visible(value, limit):
                raise ValueError(f'{name}: одна непустая строка до {limit} знаков')
        if len(self.names) > 2:
            raise ValueError('Не более двух разных параметров')

    @property
    def names(self):
        return tuple(dict.fromkeys(key for _, key in parts(self.template) if key))

    def render(self, values):
        for key in self.names:
            if not (_LINES if key == 'lines' else _TOKEN).fullmatch(values.get(key, '')):
                raise ValueError('Строк: 1–6 цифр' if key == 'lines' else 'Проверьте параметры')
        text = ''.join(values[key] if key else item for item, key in parts(self.template))
        if not visible(text, 2048):
            raise ValueError('Команда длиннее 2048 знаков')
        return text


EXAMPLES = (
    Command('Docker', 'Логи контейнера', 'docker logs --tail {lines} {container}', True),
    Command('Система', 'Статус службы', 'systemctl status {service}', True),
    Command('Система', 'Свободное место', 'df -h'),
    Command('Docker', 'Контейнеры', 'docker ps -a'),
    Command('Сеть', 'Открытые порты', 'ss -lnt'),
    Command('Git', 'Ветка и изменения', 'git status -sb', True),
    Command('Система', 'Журнал службы', 'journalctl -u {service} -n {lines}'),
)
LIMIT = 1024 * 1024
HEADER = b'VPSN1\n'


def decode(data):
    if not data.startswith(HEADER) or not data.endswith(b'\n') or data.count(b'\n') > 257:
        raise ValueError
    items = []
    for line in data.decode('utf-8').split('\n')[1:-1]:
        flag, group, title, template = line.split('\t')
        if flag not in ('0', '1'):
            raise ValueError
        items.append(Command(group, title, template, flag == '1'))
    return tuple(items)


class Library:
    def __init__(self, path, *, session=None):
        self.session = session
        self.path = path
        self.original = session.temporary('commands') if session is not None else _read_book(path, LIMIT)
        self.items = EXAMPLES if self.original is None else decode(self.original)

    def save(self, items):
        items = tuple(items)
        if len(items) > 256:
            raise ValueError('Не более 256 команд')
        data = HEADER + ''.join(
            f'{int(c.favorite)}\t{c.group}\t{c.title}\t{c.template}\n' for c in items
        ).encode('utf-8')
        if len(data) > LIMIT or decode(data) != items:
            raise ValueError('Проверьте размер и формат команд')
        if self.session is not None:
            self.session.remember('commands', self.original, data)
        else:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with _lock_directory(self.path.parent):
                if _read_book(self.path, LIMIT) != self.original:
                    raise ValueError('Файл изменился. Откройте команды заново')
                _atomic_setting(self.path, data)
        self.original, self.items = data, items
