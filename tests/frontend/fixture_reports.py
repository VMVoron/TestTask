import streamlit as st

import fakes
from analytics_app.ui import reports

if 'fake_store' not in st.session_state:
    st.session_state['fake_store'] = fakes.FakeStore()
    fakes.INSTANCES.append(st.session_state['fake_store'])

reports.page(lambda: st.session_state['fake_store'], lambda: fakes.CATALOG, fakes.PACKAGES)