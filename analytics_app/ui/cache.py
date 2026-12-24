"""Saved report history and cache maintenance."""

import streamlit as st

from analytics_app.ui.common import cache_catalog, hub_picker, period_picker
from analytics_app.ui.reports import show_run, use_as_basis


def page(store_fn, open_draft=None):
    st.title('Кэш')
    store = store_fn()
    available = cache_catalog(store)
    st.subheader('История запусков')
    if available is None:
        st.caption('История и выгрузки недоступны, пока кэш не восстановится.')
    else:
        _history(store, open_draft)
    with st.expander('Управление кэшем'):
        _maintenance(store, available)


def _history(store, open_draft):
    try:
        recent = store.recent()
    except ValueError as exc:
        st.error(str(exc))
        return
    if not recent:
        st.caption('Здесь появятся последние 20 успешных и частично успешных запусков.')
        return
    labels = {}
    for rid, run in recent.items():
        items = run.get('items') or []
        first = items[0] if items else {}
        names = first.get('name') or first.get('id', '')
        if len(items) > 1:
            names += f' +{len(items) - 1}'
        labels[rid] = f"№ {rid} · {names} · {run.get('start', '')} — {run.get('end', '')} · {run.get('time', '')}"
    if 'history_next' in st.session_state:
        st.session_state['history_pick'] = st.session_state.pop('history_next')
    if st.session_state.get('history_pick') not in labels:
        st.session_state['history_pick'] = None
    rid = st.selectbox('Сохранённый запуск', list(labels), index=None, key='history_pick',
                       format_func=labels.__getitem__, placeholder='Выберите запуск, чтобы открыть отчёт')
    if rid is None:
        return
    left, middle, right = st.columns(3)
    if left.button('Выполнить заново'):
        try:
            st.session_state['history_next'] = store.rerun(rid)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.rerun()
    if middle.button('Взять за основу'):
        try:
            use_as_basis(recent[rid])
        except ValueError as exc:
            st.error(str(exc))
        else:
            if open_draft is not None:
                open_draft()
            st.success(f'Параметры запуска № {rid} скопированы в черновик.')
    if right.button('Удалить запись'):
        st.session_state['confirm_delete'] = rid
    if st.session_state.get('confirm_delete') == rid:
        st.warning(f'Удалить запись № {rid} без возможности восстановления?')
        confirm, cancel = st.columns(2)
        if confirm.button('Подтвердить удаление', key='confirm_delete_yes'):
            try:
                store.remove(rid)
            except ValueError as exc:
                st.error(str(exc))
            else:
                if st.session_state.get('opened') == rid:
                    st.session_state['opened'] = None
                st.session_state.pop('confirm_delete', None)
                st.session_state['history_next'] = None
                st.rerun()
        if cancel.button('Отмена', key='confirm_delete_no'):
            st.session_state.pop('confirm_delete', None)
            st.rerun()
    else:
        st.session_state.pop('confirm_delete', None)
    try:
        show_run(store, rid)
    except ValueError as exc:
        st.error(str(exc))


def _maintenance(store, available):
    if st.button('Синхронизировать справочник и границы', disabled=available is None):
        try:
            store.catalog(sync=True)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.success('Справочник обновлён.')
            st.rerun()
    st.divider()
    st.subheader('Сброс выбранных пар')
    st.caption('Удаляет дневное покрытие выбранных пар и помечает устаревшими точные снимки, '
               'пересекающие выбор. Данные заранее не загружаются; затронутые отчёты потребуют пересчёта.')
    ids, days = [], None
    if available is not None:
        hubs, lo, hi = available
        ids = hub_picker(hubs, prefix='cache_')
        days = period_picker(lo, hi, prefix='cache_')
    confirmed = st.checkbox('Подтверждаю сброс выбранных пар', key='cache_reset_confirm')
    if st.button('Сбросить покрытие', disabled=not ids or days is None or not confirmed):
        try:
            store.refresh(ids, days[0], days[1])
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state['cache_reset_confirm'] = False
            st.success('Покрытие выбранных пар сброшено.')
            st.rerun()
    st.divider()
    st.subheader('Полная очистка')
    st.caption('Удаляет результаты, покрытие и историю этой установки из PostgreSQL. '
               'Импортированные шаблоны сохраняются. '
               'Факты и кэши других установок не изменяются; справочник нужно синхронизировать заново.')
    confirmed_full = st.checkbox('Подтверждаю полную очистку', key='cache_clear_confirm')
    if st.button('Очистить всё', disabled=available is None or not confirmed_full):
        try:
            store.clear()
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.session_state['opened'] = None
            st.session_state['history_next'] = None
            st.session_state.pop('confirm_delete', None)
            st.success('Кэш очищен.')
            st.rerun()
