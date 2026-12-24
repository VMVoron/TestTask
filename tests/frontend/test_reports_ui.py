"""Фронтенд-проверки UI на подменённом сервисе через Streamlit AppTest."""

from datetime import date
from pathlib import Path

from streamlit.testing.v1 import AppTest

import fakes

FIXTURES = Path(__file__).resolve().parent


def _open(name='fixture_reports.py'):
    at = AppTest.from_file(str(FIXTURES / name), default_timeout=10)
    at.run()
    return at


def _widget(at, kind, key):
    return next(item for item in getattr(at, kind) if item.key == key)


def _button(at, label):
    return next(item for item in at.button if item.label == label)


def test_tz04_ui_filters_do_not_run_report_until_submit():
    """Меняем хабы и даты — расчёт не запускается; один запуск только по кнопке «Выполнить».

    Условия: подменённое хранилище с тёплым каталогом (3 хаба, границы 01.01.2024–31.12.2025).
    Ожидаемый результат: store.run не вызывается при изменении фильтров и до нажатия кнопки;
    после нажатия — ровно один вызов с выбранными хабами и датами включительно; кнопка
    отключена при неполном фильтре. Цель: гарантировать, что rerun и правка фильтров не ведут
    к обращению к источнику.
    """
    at = _open()
    store = fakes.INSTANCES[-1]
    assert store.run_calls == []
    assert _button(at, 'Выполнить').disabled

    _widget(at, 'multiselect', 'hub_ids').set_value([1, 2])
    at.run()
    assert store.run_calls == []
    assert not _button(at, 'Выполнить').disabled

    _widget(at, 'date_input', 'period_range').set_value((date(2024, 1, 1), date(2024, 1, 3)))
    at.run()
    assert store.run_calls == []

    _button(at, 'Выполнить').click()
    at.run()
    assert len(store.run_calls) == 1
    template_ids, ids, start, end = store.run_calls[0]
    assert ids == [1, 2]
    assert (start, end) == (date(2024, 1, 1), date(2024, 1, 3))
    assert template_ids == list(fakes.PACKAGES['Дневные показатели'])


def test_tz04_ui_sessions_keep_independent_filters():
    """Две сессии держат независимые фильтры; черновик не пересчитывает открытый снимок.

    Условия: две независимые сессии AppTest с подменённым хранилищем.
    Ожидаемый результат: выбор хабов в одной сессии не влияет на другую; запуск в первой
    сессии не вызывает вычислений во второй; смена черновика после открытия снимка не
    запускает новый расчёт и не меняет параметры снимка.
    Цель: независимость вкладок и разделение черновика и открытого отчёта.
    """
    at1 = _open()
    at2 = _open()
    store1, store2 = fakes.INSTANCES

    _widget(at1, 'multiselect', 'hub_ids').set_value([1])
    at1.run()
    _widget(at2, 'multiselect', 'hub_ids').set_value([3])
    at2.run()

    assert _widget(at1, 'multiselect', 'hub_ids').value == [1]
    assert _widget(at2, 'multiselect', 'hub_ids').value == [3]

    _button(at1, 'Выполнить').click()
    at1.run()
    assert len(store1.run_calls) == 1
    assert store2.run_calls == []
    assert store1.run_calls[0][1] == [1]

    _widget(at1, 'multiselect', 'hub_ids').set_value([2])
    at1.run()
    assert len(store1.run_calls) == 1
    captions = [item.value for item in at1.caption]
    assert any('ID хабов: 1' in text for text in captions)


def test_ext_ui_cache_and_templates_pages_render():
    """Страницы «Кэш» и «SQL-шаблоны» рендерятся без исключений на подменённом сервисе.

    Условия: подменённое хранилище и каталог. Ожидаемый результат: ни одна страница не
    даёт элемент exception; кнопка синхронизации на «Кэш» вызывает store.catalog(sync=True);
    «SQL-шаблоны» показывают форматированный SQL зарегистрированных запросов.
    Цель: смоук-проверка, что сбой каталога или источника на одной странице не ломает остальные.
    """
    at = _open('fixture_cache.py')
    assert not at.exception
    store = fakes.INSTANCES[-1]
    _button(at, 'Синхронизировать справочник и границы').click()
    at.run()
    assert store.synced

    at_templates = _open('fixture_templates.py')
    assert not at_templates.exception
    assert at_templates.title[0].value == 'SQL-шаблоны'
    assert any('SELECT 1' == item.value for item in at_templates.code)


def test_basis_only_replaces_draft_with_history_selection():
    at = _open()
    store = fakes.INSTANCES[-1]
    qid = 'daily_shipments'
    history = store.run([qid], [1], date(2024, 1, 1), date(2024, 1, 3), columns={qid: ['shipments']})
    opened = store.run([qid], [2], date(2024, 1, 4), date(2024, 1, 5))
    at.session_state['opened'] = opened
    at.run()
    _widget(at, 'selectbox', 'history_pick').set_value(history).run()
    _button(at, 'Взять за основу').click().run()
    assert not at.exception and at.session_state['opened'] == opened
    assert len(store.run_calls) == len(store.recent()) == 2
    assert _widget(at, 'multiselect', 'query_ids').value == [qid]
    assert _widget(at, 'multiselect', 'hub_ids').value == [1]
    assert _widget(at, 'date_input', 'period_range').value == (date(2024, 1, 1), date(2024, 1, 3))
    assert _widget(at, 'multiselect', f'report_columns_{qid}').value == ['shipments']
    assert list(at.dataframe[0].value) == ['hub_id', 'shipments']


def test_basis_retains_unavailable_choices_until_corrected():
    at = _open()
    store = fakes.INSTANCES[-1]
    qid = 'daily_shipments'
    imported = 'imported_' + '0' * 32
    store.imports[imported] = fakes.FakeQuery(imported, 'Archived', mode='imported')
    rid = store.run([imported, qid], [1, 99], date(2023, 12, 31), date(2024, 1, 2))
    store._runs[rid]['items'][1]['columns'] = ['retired_column']
    del store.imports[imported]
    at.run()
    _button(at, 'Взять за основу').click().run()
    assert not at.exception and _button(at, 'Выполнить').disabled
    assert _widget(at, 'multiselect', 'query_ids').value == [imported, qid]
    assert _widget(at, 'multiselect', 'hub_ids').value == [1, 99]
    assert _widget(at, 'date_input', 'period_range').value[0] == date(2023, 12, 31)
    assert _widget(at, 'multiselect', f'report_columns_{qid}').value == ['retired_column']
    _widget(at, 'multiselect', 'query_ids').set_value([qid])
    _widget(at, 'multiselect', 'hub_ids').set_value([1])
    _widget(at, 'date_input', 'period_range').set_value((date(2024, 1, 1), date(2024, 1, 2)))
    _widget(at, 'multiselect', f'report_columns_{qid}').set_value(['shipments'])
    at.run()
    assert not at.exception and not _button(at, 'Выполнить').disabled and len(store.run_calls) == 1
