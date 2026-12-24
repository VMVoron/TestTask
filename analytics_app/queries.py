"""Fixed PostgreSQL templates and JSON selection."""

import re
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from threading import Lock
from types import MappingProxyType

import sqlglot
import sqlparse
from sqlglot import ErrorLevel, exp


REPORT_ROOT = Path(__file__).resolve().parents[1] / 'sql' / 'reports'
HUB = (('hub_id', int),)
DAILY = HUB + (('metric_date', date),)
TOTALS = (('shipments', int), ('returns', int), ('revenue', Decimal))
CATEGORY = (('category', str),)
CONTRACT_VERSION = 'pg-wrapper-1'
_catalog_lock = Lock()
_REPORTS = (
    ('daily_shipments', 'daily/shipments.sql', 'Отгрузки по категориям', DAILY + CATEGORY + TOTALS[:1]),
    ('daily_hub_details', 'daily/hub_details.sql', 'Показатели со справочником хабов',
     DAILY + (('name', str), ('code', str), ('region', str)) + CATEGORY + TOTALS),
    ('daily_totals', 'daily/daily_totals.sql', 'Итоги по дням', DAILY + TOTALS),
    ('daily_returns_rate', 'daily/returns_rate.sql', 'Доля возвратов', DAILY + (('return_rate', Decimal),)),
    ('daily_movements', 'daily/movements.sql', 'Движение по категориям',
     DAILY + CATEGORY + (('movement', str), ('quantity', int))),
    ('daily_category_rank', 'daily/category_rank.sql', 'Рейтинг категорий по выручке',
     DAILY + CATEGORY + (('revenue', Decimal), ('position_no', int))),
    ('period_quarterly', 'period/quarterly.sql', 'Итоги по кварталам', HUB + (('quarter_start', date),) + TOTALS),
    ('period_yearly', 'period/yearly.sql', 'Итоги по годам', HUB + (('year_start', date),) + TOTALS),
    ('period_hub_rank', 'period/hub_rank.sql', 'Рейтинг хабов по выручке',
     HUB + (('revenue', Decimal), ('position_no', int))),
)
PACKAGES = MappingProxyType({'Дневные показатели': tuple(row[0] for row in _REPORTS[:6]),
                             'За период': tuple(row[0] for row in _REPORTS[6:])})


@dataclass(frozen=True)
class Query:
    id: str
    name: str
    mode: str
    schema: tuple
    order: tuple[str, ...]
    version: str
    pg: str
    formatted: str


_ALLOWED = {
    exp.Select, exp.Union, exp.With, exp.CTE, exp.Subquery, exp.From, exp.Join,
    exp.Table, exp.TableAlias, exp.Identifier, exp.Column, exp.Star, exp.Alias,
    exp.Distinct, exp.Where, exp.Group, exp.Having, exp.Order, exp.Ordered,
    exp.Limit, exp.Offset, exp.Window, exp.Rank, exp.DenseRank,
    exp.Literal, exp.Boolean, exp.Null, exp.Paren, exp.Case, exp.If,
    exp.And, exp.Or, exp.Not, exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE,
    exp.In, exp.Between, exp.Is, exp.Exists, exp.Like, exp.ILike,
    exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg,
    exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max, exp.Round, exp.Abs,
    exp.Coalesce, exp.Nullif, exp.Lower, exp.Upper, exp.Cast, exp.DataType,
    exp.DataTypeParam, exp.Extract, exp.TimestampTrunc, exp.DateTrunc, exp.Var,
}
_TYPES = {'INT', 'BIGINT', 'DECIMAL', 'DOUBLE', 'DATE', 'BOOLEAN', 'TEXT', 'VARCHAR'}
_SOURCES = {'metrics_daily', 'hubs'}
_RESERVED = _SOURCES | {'requested', 'report'}


class _Rejected(Exception):
    """Only fixed, user-facing messages may cross the parser boundary."""


def _check(node: exp.Expression, visible: set[str], depth: int = 0) -> None:
    if depth > 32:
        raise _Rejected('слишком глубокая вложенность.')
    if type(node) not in _ALLOWED:
        raise _Rejected('недопустимая операция или функция.')
    if isinstance(node, exp.Select) and not node.expressions:
        raise _Rejected('пустой список SELECT.')
    if isinstance(node, exp.Identifier) and not re.fullmatch(r'[^\W\d]\w*', node.name):
        raise _Rejected('недопустимое имя.')
    if isinstance(node, exp.Table):
        if (type(node.this) is not exp.Identifier or node.db or node.catalog
                or node.name.lower() not in visible):
            raise _Rejected('недоступный источник данных.')
    if isinstance(node, exp.Column) and (node.db or node.catalog):
        raise _Rejected('ссылки на схемы запрещены.')
    if isinstance(node, exp.DataType) and node.this.name not in _TYPES:
        raise _Rejected('неподдерживаемый тип данных.')
    if isinstance(node, exp.Var) and node.name.upper() not in {'YEAR', 'QUARTER', 'MONTH', 'DAY'}:
        raise _Rejected('неподдерживаемая единица даты.')

    # Each CTE sees only outer sources and its earlier siblings, not itself.
    clause = node.args.get('with_')
    if clause is not None:
        if type(clause) is not exp.With or clause.args.get('recursive'):
            raise _Rejected('рекурсивные запросы запрещены.')
        visible = visible.copy()
        for cte in clause.expressions:
            name = cte.alias.lower()
            if not name or name in visible or name in _RESERVED:
                raise _Rejected('неоднозначное имя CTE.')
            _check(cte, visible, depth + 1)
            visible.add(name)
    for child in node.iter_expressions():
        if child is not clause:
            _check(child, visible, depth + 1)


def _validated(text: str) -> exp.Expression:
    statements = sqlglot.parse(text, read='postgres', error_level=ErrorLevel.RAISE)
    # A trailing comment after a terminator can produce a Semicolon node.
    trees = [s for s in statements if not isinstance(s, exp.Semicolon)]
    if len(trees) != 1 or type(trees[0]) not in (exp.Select, exp.Union):
        raise _Rejected('ожидается один SELECT без дополнительных команд.')
    tree = trees[0]
    if sum(1 for _ in tree.walk()) > 512:
        raise _Rejected('слишком сложный запрос.')
    _check(tree, _SOURCES)
    return tree


def validate_sql(text):
    try:
        if len(text.encode('utf-8')) > 65536:
            raise _Rejected('размер SQL превышает 64 КиБ.')
        parts = [part for part in sqlparse.split(text) if sqlglot.tokenize(part, read='postgres')]
        if len(parts) != 1:
            raise _Rejected('ожидается один SELECT без дополнительных команд.')
        return _validated(text).sql('postgres', comments=False, unsupported_level=ErrorLevel.RAISE)
    except _Rejected as exc:
        raise ValueError(str(exc)) from None
    except Exception:
        raise ValueError('Ошибка синтаксиса или неподдерживаемая конструкция SQL.') from None


@lru_cache(maxsize=1)
def _read_catalog():
    result = {}
    for qid, path, title, schema in _REPORTS:
        try:
            pg = validate_sql((REPORT_ROOT / path).read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeError):
            raise ValueError(f'{qid}: файл SQL отсутствует, недоступен или не в UTF-8.') from None
        except ValueError as exc:
            raise ValueError(f'{qid}: {exc}') from None
        mode = path.split('/')[0]
        order = tuple(name for name, _ in schema)
        if qid == 'period_hub_rank':
            order = ('position_no', 'hub_id')
        signature = (CONTRACT_VERSION, mode, tuple((name, kind.__name__) for name, kind in schema), order, pg)
        version = sha256(repr(signature).encode()).hexdigest()
        result[qid] = Query(qid, title, mode, schema, order, version, pg,
                            sqlparse.format(pg, reindent=True, keyword_case='upper'))
    return MappingProxyType(result)


def load_catalog():
    with _catalog_lock:
        return _read_catalog()


def parse_selection(data):
    def unique_fields(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError
        return result

    if not isinstance(data, bytes) or len(data) > 65536:
        raise ValueError('Допустим только JSON UTF-8 размером до 64 КиБ.')
    try:
        value = json.loads(data.decode('utf-8-sig'), object_pairs_hook=unique_fields)
        if (type(value) is not dict or set(value) != {'version', 'templates'}
                or type(value['version']) is not int or value['version'] != 1
                or type(value['templates']) is not list or not value['templates']
                or any(type(qid) is not str for qid in value['templates'])
                or len(set(value['templates'])) != len(value['templates'])):
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError('Неверный JSON выбора. Укажите версию 1 и список ID без повторов.') from None
    if not set(value['templates']) <= load_catalog().keys():
        raise ValueError('В JSON есть незарегистрированный шаблон.')
    return value['templates']
