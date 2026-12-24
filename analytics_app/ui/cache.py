"""Cache page: catalog sync, selected-pair reset, and full clear."""

import streamlit as st

from analytics_app.ui.common import cache_catalog, hub_picker, period_picker


def page(store_fn):
    st.title('Кэш')
    store = store_fn()
    available = cache_catalog(store)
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
            st.success('Кэш очищен.')
            st.rerun()
