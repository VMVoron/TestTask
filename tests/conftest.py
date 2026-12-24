import os

import pytest


def pytest_collection_modifyitems(items):
    if os.getenv('HUB_TEST_PG') != '1':
        skip = pytest.mark.skip(reason='HUB_TEST_PG=1 requires a disposable PostgreSQL 16 database')
        for item in items:
            if item.get_closest_marker('postgres'):
                item.add_marker(skip)
