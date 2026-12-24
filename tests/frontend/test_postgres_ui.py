from datetime import date
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest
from streamlit.util import calc_md5

from analytics_app.source import Source
from analytics_app.store import Store

MAIN = Path(__file__).resolve().parents[2] / 'main.py'


def button(at, label):
    return next(widget for widget in at.button if widget.label == label)


def navigate(at, url_path):
    # AppTest.switch_page supports file pages only; st.Page here uses callables.
    at._page_hash = calc_md5(url_path)
    return at.run()


@pytest.fixture(autouse=True)
def clear_resources():
    st.cache_resource.clear()
    yield
    st.cache_resource.clear()


def test_pages_and_sql_work_without_cache(monkeypatch):
    monkeypatch.delenv('HUB_CACHE_SCHEMA', raising=False)
    at = AppTest.from_file(str(MAIN)).run()
    assert not at.exception and any('HUB_CACHE_SCHEMA' in error.value for error in at.error)
    assert button(at, 'Выполнить').disabled
    assert button(at, 'Синхронизировать справочник и границы').disabled
    navigate(at, 'cache_page')
    assert not at.exception and button(at, 'Очистить всё').disabled
    navigate(at, 'templates_page')
    assert not at.exception and at.code


@pytest.mark.postgres
def test_real_reports_ui_preserves_draft_on_navigation_and_cache_failure(monkeypatch):
    store = Store(Source())
    store.clear()
    store.catalog(sync=True)
    try:
        with monkeypatch.context() as patch:
            methods = Store.catalog
            broken = False

            def catalog(local, sync=False):
                if broken:
                    raise ValueError('Кэш PostgreSQL недоступен.')
                return methods(local, sync)

            patch.setattr(Store, 'catalog', catalog)
            at = AppTest.from_file(str(MAIN), default_timeout=10).run()
            at.selectbox(key='report_template').set_value(('package', 'Дневные показатели')).run()
            at.multiselect(key='hub_ids').set_value([1]).run()
            days = (date(2024, 1, 1), date(2024, 1, 3))
            at.date_input(key='period_range').set_value(days).run()
            navigate(at, 'templates_page')
            navigate(at, '')
            assert at.multiselect(key='hub_ids').value == [1]
            assert at.date_input(key='period_range').value == days
            button(at, 'Выполнить').click().run()
            assert not at.exception and len(at.dataframe) == 6, [error.value for error in at.error]
            broken = True
            at.run()
            assert button(at, 'Выполнить').disabled and not at.dataframe
            broken = False
            at.run()
            assert at.multiselect(key='hub_ids').value == [1]
            assert at.date_input(key='period_range').value == days
            assert not at.exception and len(at.dataframe) == 6
            rid = at.session_state['opened']
            navigate(at, 'cache_page')
            assert not at.dataframe
            at.selectbox(key='history_pick').set_value(rid).run()
            assert not at.exception and len(at.dataframe) == 6
            assert len(at.get('download_button')) == 7
    finally:
        store.clear()
