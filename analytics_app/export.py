"""Deferred, formula-safe export of a single committed cache snapshot."""
import io
import unicodedata
from zipfile import ZIP_DEFLATED, ZipFile

from .logging_setup import traced
from .store import frame, typed_rows

ZIP_LIMIT = 64 * 1024 * 1024
ZIP_ERROR = 'Размер CSV в архиве превышает 64 МиБ. Скачайте таблицы отдельно.'


def safe(value):
    if isinstance(value, str):
        for ch in value:
            if ch.isspace() or unicodedata.category(ch) in {'Cc', 'Cf'}:
                continue
            if ch in '=+-@':
                return "'" + value
            break
    return value


def _csv(payload, view, limit=None):
    out = io.BytesIO(b'\xef\xbb\xbf')
    out.seek(3)
    if limit is not None and limit < 3:
        raise ValueError(ZIP_ERROR)

    class Sink:
        def write(self, text):
            encoded = text.encode('utf-8')
            if limit is not None and out.tell() + len(encoded) > limit:
                raise ValueError(ZIP_ERROR)
            return out.write(encoded)

    data = view.project(frame(typed_rows(payload, view), view))
    data.map(safe).rename(columns=safe).to_csv(Sink(), index=False, lineterminator='\r\n')
    return out.getvalue()


@traced('csv')
def csv_bytes(store, run_id, index):
    with store.snapshot(run_id, full=True) as (run, read_item):
        if type(index) is not int or not 0 <= index < len(run['items']):
            raise ValueError('Таблица недоступна.')
        payload, view = read_item(run['items'][index], raw=True)
    return _csv(payload, view)


@traced('zip')
def zip_bytes(store, run_id):
    with store.snapshot(run_id, full=True) as (run, read_item):
        entries = [read_item(item, raw=True) for item in run['items'] if 'snapshot_id' in item]
        if len(entries) < 2:
            raise ValueError('Для архива нужны две или более актуальные таблицы.')
    out, remaining = io.BytesIO(), ZIP_LIMIT
    with ZipFile(out, 'w', compression=ZIP_DEFLATED) as archive:
        for payload, view in entries:
            data = _csv(payload, view, remaining)
            remaining -= len(data)
            archive.writestr(f'{view.id}.csv', data)
    return out.getvalue()
