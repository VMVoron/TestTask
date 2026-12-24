"""SQL templates page: formatted SQL from the registered catalog."""

from hashlib import sha256
from pathlib import PureWindowsPath

import streamlit as st

from analytics_app.sql_import import MAX_BYTES, parse_import


def page(catalog_fn, packages, store_fn=None):
    st.title('SQL-шаблоны')
    st.header('Встроенные шаблоны')
    _builtins(catalog_fn, packages)
    if store_fn is not None:
        _imports(store_fn())


def _builtins(catalog_fn, packages):
    try:
        catalog = catalog_fn()
    except ValueError as exc:
        st.error(str(exc))
        return
    st.caption('Каталог проверяется целиком при запуске приложения; изменения файлов '
               'вступают в силу после перезапуска.')
    shown = set()
    for title, ids in packages.items():
        st.subheader(title)
        _render(catalog, ids)
        shown.update(ids)
    extra = [qid for qid in catalog if qid not in shown]
    if extra:
        st.subheader('Прочие запросы')
        _render(catalog, extra)


def _render(catalog, ids):
    for qid in ids:
        query = catalog.get(qid)
        if query is None:
            continue
        with st.expander(f'{query.name} · {qid}'):
                st.code(query.formatted, language='sql')


def _manual_input():
    raw_name = st.text_input('Название шаблона', key='sql_name')
    text = st.text_area('SQL', key='sql_text', height=150,
                        placeholder='SELECT hub_id, metric_date, shipments FROM metrics_daily;',
                        help='Один SELECT по контракту шаблонов. Нажмите Ctrl+Enter или выйдите из поля для проверки.')
    if not raw_name and not text:
        return None
    name = raw_name.strip()
    if not name:
        raise ValueError('Укажите название шаблона.')
    filename = f'{name}.sql'
    path = PureWindowsPath(filename)
    if path.name != filename or path.stem != name:
        raise ValueError('Введите название шаблона, а не путь к файлу.')
    if not text.strip():
        raise ValueError('Введите SQL запроса.')
    data = text.encode('utf-8')
    if len(data) > MAX_BYTES:
        raise ValueError('Текст SQL превышает 64 КиБ.')
    return data, filename


def _registration(store):
    mode = st.radio('Способ добавления', ('Ввести SQL', 'Загрузить .sql'), horizontal=True, key='sql_mode')
    try:
        if mode == 'Ввести SQL':
            submission = _manual_input()
        else:
            upload = st.file_uploader('Загрузить SQL-шаблон (.sql)', type=['sql'], key='sql_upload')
            submission = (upload.getvalue(), upload.name) if upload is not None else None
        if submission is None:
            return
        data, filename = submission
        query = parse_import(data, filename)
    except ValueError as exc:
        st.error(str(exc))
        return

    st.text(f'Имя шаблона: {query.name}')
    st.code(query.formatted, language='sql')
    st.caption('Колонки: ' + ', '.join(f'{name} ({kind.__name__})' for name, kind in query.schema))
    # A click made against a previous preview must not confirm different input on rerun.
    preview_key = sha256(f'{mode}\0{filename}\0'.encode('utf-8') + data).hexdigest()
    if st.button('Подтвердить регистрацию', type='primary', key=f'sql_confirm_{preview_key}'):
        try:
            qid = store.register_import(data, filename)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state['sql_notice'] = f'Шаблон доступен: {qid}'
            st.rerun()


def _imports(store):
    st.header('Импортированные шаблоны')
    try:
        catalog = store.imported_templates()
    except ValueError as exc:
        st.error(str(exc))
        st.caption('Регистрация и архивирование недоступны, пока кэш не восстановится.')
        return
    st.caption('Шаблоны общие для вкладок и процессов этой установки. Проверка файла не запускает отчёт.')
    _registration(store)
    notice = st.session_state.pop('sql_notice', None)
    if notice:
        st.success(notice)
    if not catalog:
        st.caption('Нет активных импортированных шаблонов.')
    for qid, query in catalog.items():
        with st.expander(f'{query.name} · {qid}' if not isinstance(query, str) else qid):
            if isinstance(query, str):
                st.error(query)
            else:
                st.code(query.formatted, language='sql')
            confirmed = st.checkbox('Подтверждаю архивирование', key=f'archive_confirm_{qid}')
            if st.button('Архивировать', key=f'archive_{qid}', disabled=not confirmed):
                try:
                    store.archive_import(qid)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.session_state['sql_notice'] = 'Шаблон архивирован. Действующие снимки сохранены.'
                    st.rerun()
