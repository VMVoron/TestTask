"""SQL templates page: formatted SQL from the registered catalog."""

import streamlit as st

from analytics_app.sql_import import parse_import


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


def _imports(store):
    st.header('Импортированные шаблоны')
    try:
        catalog = store.imported_templates()
    except ValueError as exc:
        st.error(str(exc))
        st.caption('Регистрация и архивирование недоступны, пока кэш не восстановится.')
        return
    st.caption('Шаблоны общие для вкладок и процессов этой установки. Проверка файла не запускает отчёт.')
    upload = st.file_uploader('Загрузить SQL-шаблон (.sql)', type=['sql'], key='sql_upload')
    if upload is not None:
        data = upload.getvalue()
        try:
            query = parse_import(data, upload.name)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.text(f'Имя шаблона: {query.name}')
            st.code(query.formatted, language='sql')
            st.caption('Колонки: ' + ', '.join(f'{name} ({kind.__name__})' for name, kind in query.schema))
            if st.button('Подтвердить регистрацию', type='primary'):
                try:
                    qid = store.register_import(data, upload.name)
                except ValueError as exc:
                    st.error(str(exc))
                else:
                    st.session_state['sql_notice'] = f'Шаблон доступен: {qid}'
                    st.rerun()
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
