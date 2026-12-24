import streamlit as st

import fakes
from analytics_app.ui import cache, reports
from analytics_app.ui.common import preserve_drafts

if 'fake_store' not in st.session_state:
    st.session_state['fake_store'] = fakes.FakeStore()
    fakes.INSTANCES.append(st.session_state['fake_store'])

preserve_drafts()
if st.session_state.get('show_cache'):
    cache.page(lambda: st.session_state['fake_store'])
else:
    reports.page(lambda: st.session_state['fake_store'], lambda: fakes.CATALOG, fakes.PACKAGES)
