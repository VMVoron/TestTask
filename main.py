import streamlit as st

from analytics_app import queries
from analytics_app.logging_setup import event, log_warning, setup_logging
from analytics_app.source import Source
from analytics_app.store import Store
from analytics_app.ui import cache, reports, templates
from analytics_app.ui.common import preserve_drafts

st.set_page_config(page_title='Аналитика хабов', layout='wide')

setup_logging()
if log_warning() and not st.session_state.get('log_warning_displayed'):
    st.warning('Файловый журнал недоступен. Отчёты продолжат работать.')
    st.session_state['log_warning_displayed'] = True


@st.cache_resource
def storage():
    return Store(Source())


@st.cache_resource
def catalog():
    return queries.load_catalog()


def reports_page():
    reports.page(storage, catalog, queries.PACKAGES)


def templates_page():
    templates.page(catalog, queries.PACKAGES, storage)


def cache_page():
    cache.page(storage, lambda: st.switch_page(report_route))


report_route = st.Page(reports_page, title='Отчёты')
page = st.navigation([report_route,
                      st.Page(templates_page, title='SQL-шаблоны'),
                      st.Page(cache_page, title='Кэш')])
try:
    preserve_drafts()
    page.run()
except ValueError as exc:
    st.error(str(exc))
except Exception:
    event('unexpected', 'ERROR')
    st.error('Ошибка локального приложения. Проверьте доступность кэша и повторите операцию.')
