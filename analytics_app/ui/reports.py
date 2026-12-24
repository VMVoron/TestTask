"""Report setup and shared rendering of saved results."""

from datetime import date, timedelta
from functools import partial

import streamlit as st

from analytics_app.ui.common import COLUMN_KEY, RESULT_SOURCES, cache_catalog, hub_picker, period_picker

CUSTOM_TEMPLATE = ('custom', '')


def page(store_fn, catalog_fn, packages):
    st.title('Отчёты')
    st.caption('Выберите шаблон, настройте выгрузку и запустите расчёт. Сохранённые запуски доступны в разделе «Кэш».')
    store = store_fn()
    available = cache_catalog(store)
    if not (available and available[0]) and st.button('Синхронизировать справочник и границы',
                                                     disabled=available is None):
        try:
            store.catalog(sync=True)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.success('Справочник обновлён.')
            st.rerun()
    _draft(store, catalog_fn, packages, available)
    opened = st.session_state.get('opened')
    if available is not None and opened is not None:
        st.divider()
        try:
            show_run(store, opened)
        except ValueError as exc:
            st.error(str(exc))


def use_as_basis(run):
    try:
        items = run['items']
        queries = [item['id'] for item in items]
        columns = {COLUMN_KEY + item['id']: list(item['columns']) for item in items if 'columns' in item}
        hubs = list(run['ids'])
        days = tuple(date.fromisoformat(run[key]) for key in ('start', 'end'))
    except (KeyError, TypeError, ValueError):
        raise ValueError('Не удалось прочитать параметры запуска.') from None
    st.session_state.update(report_template=CUSTOM_TEMPLATE, query_ids=queries, hub_ids=hubs,
                            period_mode='Диапазон', period_range=days,
                            hub_search='', hub_region='Все', hub_show_all=False)
    for key in tuple(st.session_state):
        if key.startswith(COLUMN_KEY):
            del st.session_state[key]
    st.session_state.update(columns)


def show_run(store, run_id):
    run = store.open(run_id)
    st.subheader(f'Запуск № {run_id}')
    st.caption(f"Параметры снимка: {run['start']} по {run['end']} · "
               f"ID хабов: {', '.join(map(str, run['ids']))}")
    items = run['items']
    successful = 0
    for index, item in enumerate(items):
        st.subheader(item['name'])
        if 'error' in item:
            st.error(item['error'])
            continue
        if 'table' not in item:
            st.warning('Нужен пересчёт: снимок устарел или версия запроса изменилась.')
            continue
        successful += 1
        status = item.get('status', '')
        caption = f'{RESULT_SOURCES.get(status, status or "результат готов")} · строк: {item.get("row_count", "?")}'
        if item.get('row_count') == 0:
            caption += ' · пустой результат'
        ranges = item.get('ranges')
        if ranges:
            caption += ' · загружено из PostgreSQL: ' + '; '.join(
                f'хаб {h}: {a} по {b}' for h, a, b in ranges)
        st.caption(caption)
        table = item['table']
        st.dataframe(table, hide_index=True)
        total = item.get('row_count')
        if total is not None and total > len(table):
            st.caption(f'Показан предпросмотр: {len(table)} из {total} строк. Полный объём — в CSV.')
        st.download_button('Скачать CSV', partial(_csv, store, run_id, index),
                           f'report_{run_id}_{index + 1}.csv', 'text/csv',
                           key=f'csv_{run_id}_{index}', on_click='ignore')
    if successful >= 2:
        if successful < len(items):
            st.caption(f'Частичный набор: в ZIP войдут {successful} успешных таблиц из {len(items)} запросов.')
        st.download_button('Скачать все CSV (ZIP)', partial(_zip, store, run_id),
                           f'report_{run_id}.zip', 'application/zip',
                           key=f'zip_{run_id}', on_click='ignore')


def _csv(store, run_id, index):
    from analytics_app.export import csv_bytes
    return csv_bytes(store, run_id, index)


def _zip(store, run_id):
    from analytics_app.export import zip_bytes
    return zip_bytes(store, run_id)


def _reset_filters(lo, hi):
    st.session_state['hub_ids'] = []
    st.session_state['hub_search'] = ''
    st.session_state['hub_region'] = 'Все'
    st.session_state['hub_show_all'] = False
    st.session_state['period_mode'] = 'Диапазон'
    if lo is not None and hi is not None:
        st.session_state['period_range'] = (max(lo, hi - timedelta(days=2)), hi)
        st.session_state['period_day'] = hi


def _draft(store, catalog_fn, packages, available):
    try:
        builtins = catalog_fn()
    except ValueError as exc:
        st.error(str(exc))
        builtins = {}
    catalog = dict(builtins)
    if available is not None:
        try:
            imported = store.imported_templates()
        except ValueError as exc:
            st.error(str(exc))
        else:
            for qid, query in imported.items():
                if isinstance(query, str):
                    st.warning(f'{qid}: {query}')
                else:
                    catalog[qid] = query
    def label(qid):
        if qid not in catalog:
            return f'Недоступен: {qid}'
        origin = 'Встроенный' if qid in builtins else 'Импортированный'
        return f'{catalog[qid].name} ({qid}) · {origin}'

    st.subheader('1. Шаблон')
    labels = {('query', qid): label(qid) for qid in catalog}
    labels.update({('package', title): f'Пакет: {title}' for title in packages})
    labels[CUSTOM_TEMPLATE] = 'Свой набор шаблонов'
    saved_template = st.session_state.get('report_template')
    if saved_template is not None and saved_template not in labels:
        labels[saved_template] = f'Недоступен: {saved_template[1]}'
    template = st.selectbox('Шаблон отчёта', list(labels), index=None, key='report_template',
                            format_func=labels.__getitem__, placeholder='Выберите шаблон или пакет')
    if template is None:
        st.button('Выполнить', type='primary', disabled=True)
        return
    kind, selection = template
    if kind == 'custom':
        saved = st.session_state.get('query_ids') or []
        options = list(dict.fromkeys([*catalog, *saved]))
        query_ids = st.multiselect('Шаблоны в наборе', options, key='query_ids', format_func=label)
    elif kind == 'package':
        query_ids = list(packages.get(selection, ()))
    else:
        query_ids = [selection]
    if not query_ids:
        st.info('Выберите хотя бы один доступный шаблон.')
        st.button('Выполнить', type='primary', disabled=True)
        return

    unavailable = [qid for qid in query_ids if qid not in catalog]
    if unavailable:
        st.warning('Недоступные или архивные шаблоны: ' + ', '.join(unavailable) + '. Измените выбор.')
    with st.expander('Посмотреть SQL'):
        for qid in query_ids:
            query = catalog.get(qid)
            if query is not None:
                st.code(query.formatted, language='sql')
    columns, invalid_columns = {}, False
    with st.container(border=True):
        st.subheader('2. Поля выгрузки')
        st.caption('Порядок выбора сохраняется в предпросмотре, CSV и ZIP. Расчёт не меняется.')
        for qid in query_ids:
            if qid not in catalog:
                continue
            names = [name for name, _ in catalog[qid].schema]
            key = COLUMN_KEY + qid
            saved_columns = st.session_state.get(key)
            choices = list(dict.fromkeys([*names, *(saved_columns or [])]))
            picked = st.multiselect(f'Колонки: {catalog[qid].name}', choices, key=key,
                                    default=names if saved_columns is None else None,
                                    format_func=lambda name, valid=frozenset(names):
                                    name if name in valid else f'Недоступна: {name}')
            if not picked or len(set(picked)) != len(picked) or any(name not in names for name in picked):
                invalid_columns = True
                st.warning(f'{catalog[qid].name}: укажите хотя бы одну колонку и уберите несовместимые.')
            columns[qid] = picked
    with st.container(border=True):
        st.subheader('3. Фильтры')
        if available is None:
            lo = hi = days = None
            ids = []
            st.info('Выбор хабов и дат станет доступен после восстановления кэша. Черновик сохранён в этой вкладке.')
        else:
            hubs, lo, hi = available
            left, right = st.columns(2)
            with left:
                ids = hub_picker(hubs)
            with right:
                days = period_picker(lo, hi)
    missing_hubs = available is not None and not set(ids) <= {hub[0] for hub in available[0]}
    invalid = days is None or missing_hubs or unavailable or invalid_columns
    run, reset = st.columns(2)
    if run.button('Выполнить', type='primary', disabled=bool(not ids or not query_ids or invalid)):
        try:
            with st.spinner('Подготовка отчёта'):
                st.session_state['opened'] = store.run(query_ids, ids, days[0], days[1], columns=columns)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.rerun()
    reset.button('Сбросить фильтры', disabled=available is None, on_click=_reset_filters, args=(lo, hi))
