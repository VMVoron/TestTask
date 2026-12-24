"""Reports page: history, opened snapshots, and the draft report form."""

import hashlib
from datetime import date, timedelta
from functools import partial

import streamlit as st

from analytics_app.ui.common import COLUMN_KEY, RESULT_SOURCES, cache_catalog, hub_picker, period_picker


def page(store_fn, catalog_fn, packages):
    st.title('Отчёты')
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
    if available is not None:
        _history(store)
    else:
        st.subheader('Недавние отчёты')
        st.caption('Действия истории и скачивание недоступны, пока кэш не восстановится.')
    opened = st.session_state.get('opened')
    if available is not None and opened is not None:
        try:
            _show_run(store, opened)
        except ValueError as exc:
            st.error(str(exc))
    st.divider()
    st.subheader('Новый отчёт')
    _draft(store, catalog_fn, packages, available)


def _history(store):
    st.subheader('Недавние отчёты')
    try:
        recent = store.recent()
    except ValueError as exc:
        st.error(str(exc))
        return
    if not recent:
        st.caption('Здесь появятся последние 20 успешных и частично успешных запусков.')
        return
    labels = {i: f"№ {i} · {r.get('time', '')} · {r.get('start', '')} по {r.get('end', '')}"
              for i, r in recent.items()}
    if st.session_state.get('history_pick') not in labels:
        st.session_state['history_pick'] = next(iter(labels))
    rid = st.selectbox('Запуск', labels, format_func=labels.get, key='history_pick')
    left, middle, basis, right = st.columns(4)
    if left.button('Открыть'):
        st.session_state['opened'] = rid
    if middle.button('Выполнить заново'):
        try:
            st.session_state['opened'] = store.rerun(rid)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.rerun()
    if basis.button('Взять за основу'):
        _use_as_basis(recent[rid])
        st.success(f'Параметры запуска № {rid} скопированы в черновик.')
    if right.button('Удалить запись'):
        st.session_state['confirm_delete'] = rid
    pending = st.session_state.get('confirm_delete')
    if pending in recent:
        st.warning(f'Удалить запись № {pending} без возможности восстановления?')
        confirm, cancel = st.columns(2)
        if confirm.button('Подтвердить удаление', key='confirm_delete_yes'):
            try:
                store.remove(pending)
            except ValueError as exc:
                st.error(str(exc))
            else:
                if st.session_state.get('opened') == pending:
                    st.session_state['opened'] = None
                st.session_state['confirm_delete'] = None
                st.rerun()
        if cancel.button('Отмена', key='confirm_delete_no'):
            st.session_state['confirm_delete'] = None
            st.rerun()


def _use_as_basis(run):
    try:
        items = run['items']
        queries = [item['id'] for item in items]
        columns = {COLUMN_KEY + item['id']: list(item['columns']) for item in items if 'columns' in item}
        hubs = list(run['ids'])
        days = tuple(date.fromisoformat(run[key]) for key in ('start', 'end'))
    except (KeyError, TypeError, ValueError):
        raise ValueError('Не удалось прочитать параметры запуска.') from None
    st.session_state.update(query_ids=queries, hub_ids=hubs, period_mode='Диапазон', period_range=days,
                            hub_search='', hub_region='Все', hub_show_all=False)
    for key in tuple(st.session_state):
        if key.startswith(COLUMN_KEY):
            del st.session_state[key]
    st.session_state.update(columns)


def _show_run(store, run_id):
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
                           key=f'csv_{run_id}_{index}')
    if successful >= 2:
        if successful < len(items):
            st.caption(f'Частичный набор: в ZIP войдут {successful} успешных таблиц из {len(items)} запросов.')
        st.download_button('Скачать все CSV (ZIP)', partial(_zip, store, run_id),
                           f'report_{run_id}.zip', 'application/zip',
                           key=f'zip_{run_id}')


def _csv(store, run_id, index):
    from analytics_app.export import csv_bytes
    return csv_bytes(store, run_id, index)


def _zip(store, run_id):
    from analytics_app.export import zip_bytes
    return zip_bytes(store, run_id)


def _package_changed(packages):
    st.session_state['query_ids'] = list(packages[st.session_state['package']])


def _reset_filters(lo, hi):
    st.session_state['hub_ids'] = []
    st.session_state['hub_search'] = ''
    st.session_state['hub_region'] = 'Все'
    st.session_state['hub_show_all'] = False
    st.session_state['period_mode'] = 'Диапазон'
    if lo is not None and hi is not None:
        st.session_state['period_range'] = (max(lo, hi - timedelta(days=2)), hi)
        st.session_state['period_day'] = hi


def _apply_import(upload):
    data = upload.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    if st.session_state.get('imported_selection') == digest:
        return
    st.session_state['imported_selection'] = digest
    if len(data) > 65536:
        st.error('Файл превышает 64 КиБ.')
        return
    from analytics_app.queries import parse_selection
    try:
        ids = parse_selection(data)
    except ValueError as exc:
        st.error(str(exc))
        return
    st.session_state['query_ids'] = list(ids)
    st.success(f'Импортировано запросов: {len(ids)}. Порядок сохранён.')


def _draft(store, catalog_fn, packages, available):
    st.caption('Выберите запросы, хабы и период; вычисление запускается только кнопкой «Выполнить».')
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
    titles = list(packages)
    if titles and st.session_state.get('package') not in titles:
        st.session_state['package'] = titles[0]
    st.selectbox('Пакет', titles, key='package', on_change=_package_changed, args=(packages,))
    upload = st.file_uploader('Импорт набора шаблонов (JSON)', type=['json'], key='selection_upload')
    if upload is not None:
        _apply_import(upload)
    st.session_state.setdefault('query_ids', list(packages[titles[0]]) if titles else [])
    saved = st.session_state['query_ids']
    options = list(dict.fromkeys([*catalog, *saved]))

    def label(qid):
        if qid not in catalog:
            return f'Недоступен: {qid}'
        origin = 'Встроенный' if qid in builtins else 'Импортированный'
        return f'{catalog[qid].name} ({qid}) · {origin}'

    query_ids = st.multiselect('Запросы', options, key='query_ids', format_func=label)
    unavailable = [qid for qid in query_ids if qid not in catalog]
    if unavailable:
        st.warning('Недоступные или архивные шаблоны: ' + ', '.join(unavailable) + '. Уберите их из выбора.')
    with st.expander('Посмотреть SQL'):
        for qid in st.session_state.get('query_ids') or []:
            query = catalog.get(qid)
            if query is not None:
                st.code(query.formatted, language='sql')
    columns, invalid_columns = {}, False
    with st.expander('Видимые колонки'):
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
    if available is None:
        lo = hi = days = None
        ids = []
        st.info('Выбор хабов и дат станет доступен после восстановления кэша. Черновик сохранён в этой вкладке.')
    else:
        hubs, lo, hi = available
        ids = hub_picker(hubs)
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
