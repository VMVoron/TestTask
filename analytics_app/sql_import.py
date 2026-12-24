"""Parser and compiler for the small, typed SQL import language (not general SQL)."""

import re
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import PureWindowsPath

from .queries import Query

CONTRACT_VERSION = 1
MAX_BYTES = 65536
INVALID = 'Неподдерживаемое определение SQL. Проверьте источники, выражения, типы и имена колонок.'
_SOURCES = {
    'metrics_daily': dict(hub_id=int, metric_date=date, category=str, shipments=int, returns=int, revenue=Decimal),
    'hubs': dict(hub_id=int, name=str, code=str, region=str, system_a=int, system_b=int),
}
_KINDS = {kind.__name__: kind for kind in (int, str, Decimal, date)}
_ID = re.compile(r'[a-z_][a-z_0-9]{0,62}', re.ASCII)
_TOKEN = re.compile(
    r"(?P<space>[ \t\r\n]+)|(?P<line>--[^\r\n]*)|(?P<block>/\*.*?\*/)"
    r"|(?P<quoted>\"[a-z_][a-z_0-9]{0,62}\")|(?P<word>[A-Za-z_][A-Za-z_0-9]*)"
    r"|(?P<string>'(?:[^'\\\x00-\x1f\x7f]|'')*')|(?P<number>-?[0-9]+(?:\.[0-9]+)?)"
    r"|(?P<symbol><=|>=|<>|!=|[.,;()*=<>])", re.DOTALL,
)
_COMPARISONS = {'=', '<>', '!=', '<', '>', '<=', '>='}
_AGGREGATES = {'count', 'sum', 'avg', 'min', 'max'}
_KEYWORDS = {'select', 'from', 'as', 'inner', 'join', 'on', 'where', 'and', 'group', 'by', 'date'}


def encode_schema(schema):
    return [[name, kind.__name__] for name, kind in schema]


def decode_schema(value):
    if (type(value) is not list or not 1 <= len(value) <= 64
            or any(type(pair) is not list or len(pair) != 2 or type(pair[0]) is not str
                   or not _ID.fullmatch(pair[0]) or type(pair[1]) is not str or pair[1] not in _KINDS
                   for pair in value)):
        raise ValueError(INVALID)
    schema = tuple((name, _KINDS[kind]) for name, kind in value)
    if len(dict(schema)) != len(schema) or dict(schema).get('hub_id') is not int:
        raise ValueError(INVALID)
    return schema


def _tokens(text):
    if '\x00' in text or len(text.encode('utf-8')) > MAX_BYTES:
        raise ValueError(INVALID)
    result, pos = [], 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None or len(result) >= 1024:
            raise ValueError(INVALID)
        pos = match.end()
        kind, token = match.lastgroup, match[0]
        if kind == 'block' and '/*' in token[2:-2]:
            raise ValueError(INVALID)
        if kind not in {'space', 'line', 'block'}:
            result.append((kind, token.lower() if kind == 'word' else token))
    return result


def _quote(name):
    # All callers pass identifiers checked against _ID.
    return f'"{name}"'


class _Select:
    def __init__(self, tokens):
        self.tokens = iter(tokens)
        self.current = next(self.tokens, (None, None))
        self.sources = {}

    def take(self):
        token = self.current[1]
        self.current = next(self.tokens, (None, None))
        return token

    def accept(self, value):
        if self.current[0] in {'word', 'symbol'} and self.current[1] == value:
            self.take()
            return True
        return False

    def expect(self, value):
        if not self.accept(value):
            raise ValueError(INVALID)

    def identifier(self):
        kind, value = self.current
        if kind == 'quoted':
            value = value[1:-1]
        elif kind != 'word' or value in _KEYWORDS:
            raise ValueError(INVALID)
        if not _ID.fullmatch(value):
            raise ValueError(INVALID)
        self.take()
        return value

    def column(self):
        name = self.identifier()
        return (name, self.identifier()) if self.accept('.') else (None, name)

    def resolve(self, column):
        scope, name = column
        matches = [(alias, _SOURCES[table][name]) for alias, table in self.sources.items()
                   if (scope is None or scope == alias) and name in _SOURCES[table]]
        if len(matches) != 1:
            raise ValueError(INVALID)
        alias, kind = matches[0]
        return f'{_quote(alias)}.{_quote(name)}', kind, alias

    def table(self):
        source = self.identifier()
        alias = self.identifier() if self.accept('as') else source
        if source not in _SOURCES or source in self.sources.values() or alias in self.sources:
            raise ValueError(INVALID)
        self.sources[alias] = source
        return f'{_quote(source)} AS {_quote(alias)}'

    def projection(self):
        kind, token = self.current
        aggregate = kind == 'word' and token in _AGGREGATES
        # Aggregate names also work as column names if not followed by a call.
        if aggregate:
            self.take()
            aggregate = self.accept('(')
        if aggregate:
            argument = None if token == 'count' and self.accept('*') else self.column()
            self.expect(')')
        elif kind == 'word' and token in _AGGREGATES:
            argument = (token, self.identifier()) if self.accept('.') else (None, token)
        else:
            argument = self.column()
        name = self.identifier() if self.accept('as') else (argument[1] if not aggregate else None)
        if name is None:
            raise ValueError(INVALID)
        return name, argument, token if aggregate else None

    def filter(self):
        column, kind, _ = self.resolve(self.column())
        op = self.take() if self.current[0] == 'symbol' else None
        if op not in _COMPARISONS:
            raise ValueError(INVALID)
        date_literal = self.accept('date')
        token_kind, value = self.current
        if date_literal and kind is date and token_kind == 'string':
            parsed = date.fromisoformat(value[1:-1])
            if parsed.isoformat() != value[1:-1]:
                raise ValueError(INVALID)
            value = f"DATE '{parsed.isoformat()}'"
        elif not date_literal and kind is str and token_kind == 'string':
            # Only quote-doubled strings without backslashes or control characters enter here.
            pass
        elif not date_literal and kind in (int, Decimal) and token_kind == 'number' and len(value) <= 39:
            if kind is int:
                if '.' in value or abs(int(value)) > 2147483647:
                    raise ValueError(INVALID)
                value = str(int(value))
            else:
                value = format(Decimal(value), 'f')
                if '.' not in value:
                    value += '.0'
                if len(value) > 39:
                    raise ValueError(INVALID)
        else:
            raise ValueError(INVALID)
        self.take()
        return f'{column} {"<>" if op == "!=" else op} {value}'

    def compile(self):
        self.expect('select')
        projections = [self.projection()]
        while self.accept(','):
            projections.append(self.projection())
        self.expect('from')
        source = self.table()
        inner = self.accept('inner')
        if inner or self.current == ('word', 'join'):
            self.expect('join')
            source += f' JOIN {self.table()}'
            self.expect('on')
            left = self.column()
            self.expect('=')
            right = self.column()
            a, _, a_scope = self.resolve(left)
            b, _, b_scope = self.resolve(right)
            if left[1] != 'hub_id' or right[1] != 'hub_id' or a_scope == b_scope:
                raise ValueError(INVALID)
            source += f' ON {a} = {b}'
        filters = []
        if self.accept('where'):
            filters.append(self.filter())
            while self.accept('and'):
                filters.append(self.filter())
        group = []
        if self.accept('group'):
            self.expect('by')
            group.append(self.resolve(self.column())[0])
            while self.accept(','):
                group.append(self.resolve(self.column())[0])
        self.accept(';')
        if self.current != (None, None):
            raise ValueError(INVALID)

        grouped = bool(group) or any(aggregate for _, _, aggregate in projections)
        schema, output = [], []
        for name, argument, aggregate in projections:
            expr, kind, _ = self.resolve(argument) if argument else ('*', None, None)
            if name == 'hub_id' and (aggregate or argument[1] != 'hub_id'):
                raise ValueError(INVALID)
            if aggregate:
                if aggregate in {'sum', 'avg'} and kind not in (int, Decimal):
                    raise ValueError(INVALID)
                expr = f'{aggregate.upper()}({expr})'
                if aggregate == 'count':
                    kind = int  # bigint
                elif aggregate == 'avg':
                    kind = Decimal  # numeric
                # SUM(integer) is bigint; SUM(numeric) is numeric. MIN/MAX preserve type.
            elif grouped and expr not in group:
                raise ValueError(INVALID)
            output.append(f'{expr} AS {_quote(name)}')
            schema.append((name, kind))
        schema = decode_schema(encode_schema(schema))
        pg = f'SELECT {", ".join(output)}\nFROM {source}'
        if filters:
            pg += f'\nWHERE {" AND ".join(filters)}'
        if group:
            pg += f'\nGROUP BY {", ".join(group)}'
        if len(pg.encode('utf-8')) > MAX_BYTES:
            raise ValueError(INVALID)
        return pg, schema


def compile_import(definition, query_id, name):
    try:
        if type(definition) is not str or type(name) is not str or not re.fullmatch(r'[\w .()-]{1,120}', name):
            raise ValueError(INVALID)
        pg, schema = _Select(_tokens(definition)).compile()
        if len(_tokens(pg)) >= 1024:
            raise ValueError(INVALID)
    except (ValueError, ArithmeticError, UnicodeError):
        raise ValueError(INVALID) from None
    version = sha256(f'{CONTRACT_VERSION}\n{pg}'.encode('utf-8')).hexdigest()
    return Query(query_id, name, 'imported', schema, tuple(column for column, _ in schema), version, pg, pg)


def parse_import(data, filename):
    if (type(data) is not bytes or len(data) > MAX_BYTES or type(filename) is not str
            or PureWindowsPath(filename).suffix.lower() != '.sql'):
        raise ValueError('Выберите один файл .sql в UTF-8 размером до 64 КиБ.')
    try:
        text = data.decode('utf-8-sig')
    except UnicodeError:
        raise ValueError('Файл SQL должен быть в UTF-8.') from None
    return compile_import(text, '', PureWindowsPath(filename).stem)
