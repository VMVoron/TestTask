import streamlit as st

import fakes
from analytics_app.ui import templates

if 'fake_store' not in st.session_state:
    st.session_state['fake_store'] = fakes.FakeStore()

templates.page(lambda: fakes.CATALOG, fakes.PACKAGES, lambda: st.session_state['fake_store'])
