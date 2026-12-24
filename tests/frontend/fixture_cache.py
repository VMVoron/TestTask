import streamlit as st

import fakes
from analytics_app.ui import cache

if 'fake_store' not in st.session_state:
    st.session_state['fake_store'] = fakes.FakeStore()
    fakes.INSTANCES.append(st.session_state['fake_store'])

cache.page(lambda: st.session_state['fake_store'])