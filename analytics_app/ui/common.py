"""Shared widgets and session-state helpers for the Streamlit views."""

import calendar
from datetime import date, timedelta

import streamlit as st

RESULT_SOURCES = {
    'cache': 'из кэша',
    'pg': 'рассчитано PostgreSQL: недостающие пары',
    'period': 'пересчитан весь период',
}
COLUMN_KEY = 'report_columns_'


def preserve_drafts():
    keys = ('hub_ids', 'hub_search', 'hub_region', 'hub_show_all', 'period_mode',
            'period_range', 'period_day', 'period_year', 'period_month', 'period_quarter')
    columns = tuple(key for key in st.session_state if key.startswith(COLUMN_KEY))
    for key in (*keys, *(f'cache_{key}' for key in keys), 'report_template', 'query_ids', *columns):
        if key in st.session_state:
            st.session_state[key] = st.session_state[key]


def cache_catalog(store):
    st.caption('Источник и кэш: PostgreSQL. История и выгрузки требуют доступного кэша.')
    try:
        hubs, lo, hi = store.catalog()
        sync = store.catalog_time() if hubs else None
    except ValueError as exc:
        st.error(str(exc))
        return None
    if hubs:
        st.caption(f'Опубликованные границы: {lo} по {hi} включительно · '
                   f'последняя синхронизация справочника: {sync or "не выполнялась"}.')
    else:
        st.caption('Справочник хабов и опубликованные границы ещё не синхронизированы.')
    return hubs, lo, hi


def _select_visible(ids, prefix):
    st.session_state[f'{prefix}hub_ids'] = list(ids)


def _clear_hubs(prefix):
    st.session_state[f'{prefix}hub_ids'] = []


def hub_picker(hubs, prefix=''):
    st.subheader('Хабы')
    if not hubs:
        st.info('Справочник хабов не синхронизирован: сначала выполните синхронизацию на странице «Кэш».')
        return []
    labels = {h[0]: f'{h[1]} · {h[2]} · {h[3]}' for h in hubs}
    search = st.text_input('Поиск по названию, коду или ID внешней системы', key=f'{prefix}hub_search')
    regions = ['Все'] + sorted({h[3] for h in hubs})
    region = st.selectbox('Регион', regions, key=f'{prefix}hub_region')
    show_all = st.checkbox('Показать все хабы', key=f'{prefix}hub_show_all')
    needle = search.strip().lower()
    visible = [h[0] for h in hubs
               if (region == 'Все' or h[3] == region)
               and (show_all or not needle
                    or needle in h[1].lower() or needle in h[2].lower()
                    or needle in str(h[4]) or needle in str(h[5]))]
    selected = st.session_state.get(f'{prefix}hub_ids') or []
    missing = [hub for hub in selected if hub not in labels]
    if missing:
        st.warning('Недоступные хабы: ' + ', '.join(map(str, missing)) + '. Уберите их из выбора.')
    options = list(dict.fromkeys([*visible, *selected]))
    left, right = st.columns(2)
    left.button('Выбрать видимые', disabled=not visible, on_click=_select_visible, args=(visible, prefix))
    right.button('Очистить выбор', on_click=_clear_hubs, args=(prefix,))
    st.multiselect('Хабы', options, key=f'{prefix}hub_ids',
                   format_func=lambda hub: labels.get(hub, f'Недоступен: {hub}'))
    st.caption(f'Выбрано хабов: {len(st.session_state.get(f"{prefix}hub_ids") or [])}')
    return st.session_state.get(f'{prefix}hub_ids') or []


def _last_day(year, month):
    return calendar.monthrange(year, month)[1]


def period_picker(lo, hi, prefix=''):
    st.subheader('Период')
    if lo is None or hi is None:
        st.info('Опубликованные границы неизвестны: сначала синхронизируйте справочник.')
        return None
    mode = st.radio('Режим периода', ['Диапазон', 'День', 'Месяц', 'Квартал', 'Год'],
                    horizontal=True, key=f'{prefix}period_mode')
    if mode == 'Диапазон':
        st.session_state.setdefault(f'{prefix}period_range', (max(lo, hi - timedelta(days=2)), hi))
        saved = st.session_state[f'{prefix}period_range'] or ()
        bounds = [day for day in saved if type(day) is date]
        days = st.date_input('Даты включительно', key=f'{prefix}period_range',
                             min_value=min([lo, *bounds]), max_value=max([hi, *bounds]))
        if not isinstance(days, (tuple, list)) or len(days) != 2 or days[0] is None or days[1] is None:
            st.error('Укажите обе даты начала и конца включительно.')
            return None
        start, end = days
        if start > end:
            st.error('Дата начала позже даты конца.')
            return None
        if start < lo or end > hi:
            st.error('Диапазон выходит за опубликованные границы. Уточните даты: автоматически они не исправляются.')
            return None
    elif mode == 'День':
        day_key = f'{prefix}period_day'
        st.session_state.setdefault(day_key, hi)
        if st.session_state[day_key] is None or not lo <= st.session_state[day_key] <= hi:
            st.session_state[day_key] = hi
        day = st.date_input('Дата', key=day_key, min_value=lo, max_value=hi)
        start = end = day
    else:
        years = list(range(lo.year, hi.year + 1))
        year_key = f'{prefix}period_year'
        if st.session_state.get(year_key) not in years:
            st.session_state[year_key] = hi.year
        year = st.selectbox('Год', years, key=year_key)
        if mode == 'Месяц':
            months = [m for m in range(1, 13)
                      if date(year, m, 1) <= hi and date(year, m, _last_day(year, m)) >= lo]
            month_key = f'{prefix}period_month'
            if st.session_state.get(month_key) not in months:
                st.session_state[month_key] = months[0]
            month = st.selectbox('Месяц', months, key=month_key,
                                 format_func=lambda m: date(year, m, 1).strftime('%m.%Y'))
            full = (date(year, month, 1), date(year, month, _last_day(year, month)))
        elif mode == 'Квартал':
            quarters = [q for q in range(1, 5)
                        if date(year, 3 * q - 2, 1) <= hi
                        and date(year, 3 * q, _last_day(year, 3 * q)) >= lo]
            quarter_key = f'{prefix}period_quarter'
            if st.session_state.get(quarter_key) not in quarters:
                st.session_state[quarter_key] = quarters[0]
            quarter = st.selectbox('Квартал', quarters, key=quarter_key, format_func=lambda q: f'Q{q}')
            full = (date(year, 3 * quarter - 2, 1), date(year, 3 * quarter, _last_day(year, 3 * quarter)))
        else:
            full = (date(year, 1, 1), date(year, 12, 31))
        start, end = max(lo, full[0]), min(hi, full[1])
        if (start, end) != full:
            st.caption('Неполный период: пресет урезан опубликованными границами.')
    st.caption(f'Интервал: {start} по {end} включительно.')
    return start, end
