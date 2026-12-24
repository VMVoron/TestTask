"""One queued, redacted log sink and one maintenance timer per process."""
import atexit
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
from pathlib import Path
from threading import RLock, Timer
from uuid import uuid4

from loguru import logger

MAX_BYTES = 10 * 1024 * 1024
MAX_AGE = 14 * 24 * 3600
NAME = re.compile(r'hub-\d{8}-\d+-[0-9a-f]{12}\.log')
CODES = frozenset('app run sync reset clear remove csv zip import pg_batch pg_unavailable pg_timeout '
                  'cache_lookup publish partial validation unexpected'.split())
_id = ContextVar('operation_id', default='-')
_lock = RLock()
_handler = None
_sink = None
_timer = None
_attempted = False
_failed = False


class FileSink:
    def __init__(self, path):
        self.path = path
        self.lock = RLock()
        self.current = None
        self.file = None
        self.day = ''
        self.size = 0
        path.mkdir(parents=True, exist_ok=True)
        self.rotate(time.time())

    def clean(self, ts):
        with self.lock:
            for entry in self.path.iterdir():
                try:
                    if (entry != self.current and NAME.fullmatch(entry.name) and not entry.is_symlink()
                            and entry.is_file() and entry.stat().st_mtime < ts - MAX_AGE):
                        entry.unlink()
                except OSError:
                    continue

    def rotate(self, ts):
        day = datetime.fromtimestamp(ts).strftime('%Y%m%d')
        current = self.path / f'hub-{day}-{os.getpid()}-{uuid4().hex[:12]}.log'
        file = current.open('xb')
        if self.file is not None:
            self.file.close()
        self.current, self.file, self.day, self.size = current, file, day, 0
        self.clean(ts)

    def write(self, text):
        global _failed
        ts = time.time()
        data = str(text).encode('utf-8')
        with self.lock:
            try:
                if self.day != datetime.fromtimestamp(ts).strftime('%Y%m%d') or self.size + len(data) > MAX_BYTES:
                    self.rotate(ts)
                self.file.write(data)
                self.file.flush()
                self.size += len(data)
            except OSError:
                _failed = True


def _maintenance():
    global _timer, _failed
    with _lock:
        if _sink is None:
            return
        try:
            _sink.clean(time.time())
        except OSError:
            _failed = True
        _timer = Timer(86400, _maintenance)
        _timer.daemon = True
        _timer.start()


def setup_logging(root=None):
    global _handler, _sink, _attempted, _failed
    with _lock:
        if _attempted:
            return not _failed
        _attempted = True
        path = Path(root) if root is not None else Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'HubAnalytics' / 'logs'
        try:
            _sink = FileSink(path)
            try:
                logger.remove(0)
            except ValueError:
                pass
            _handler = logger.add(_sink, enqueue=True, diagnose=False, backtrace=False, catch=False,
                                  filter=lambda record: record['extra'].get('hub_event') is True,
                                  format='{time:YYYY-MM-DD HH:mm:ss.SSS Z} {level} {message}')
        except (OSError, RuntimeError):
            _failed = True
            if _sink is not None:
                _sink.file.close()
                _sink = None
            return False
        _maintenance()
        atexit.register(shutdown_logging)
        event('app', phase=1)
        return True


def shutdown_logging():
    global _handler, _sink, _timer
    with _lock:
        if _handler is None:
            return
        if _timer is not None:
            _timer.cancel()
            _timer = None
        event('app', phase=2)
        logger.complete()
        logger.remove(_handler)
        _sink.file.close()
        _handler = _sink = None


def log_warning():
    return _failed


def event(code, level='INFO', **counts):
    if _handler is None or code not in CODES or level not in {'INFO', 'WARNING', 'ERROR'}:
        return
    numbers = ' '.join(f'{key}={value}' for key, value in counts.items()
                       if key in {'phase', 'elapsed_ms', 'hits', 'misses', 'pairs', 'rows', 'tables', 'errors'}
                       and type(value) is int)
    logger.bind(hub_event=True).opt(depth=1).log(level, '{} op={} {}', code, _id.get(), numbers)


@contextmanager
def operation(code):
    # Service calls reuse the ID from the parent UI operation.
    if _id.get() != '-':
        yield _id.get()
        return
    op = uuid4().hex[:12]
    token = _id.set(op)
    start = time.monotonic()
    event(code, phase=1)
    try:
        yield op
    except ValueError:
        event(code, 'WARNING', phase=3, elapsed_ms=int((time.monotonic()-start)*1000))
        raise
    except Exception:
        event('unexpected', 'ERROR', elapsed_ms=int((time.monotonic()-start)*1000))
        raise
    else:
        event(code, phase=2, elapsed_ms=int((time.monotonic()-start)*1000))
    finally:
        _id.reset(token)


def traced(code):
    def decorate(func):
        @wraps(func)
        def wrapped(*args, **kwargs):
            with operation(code):
                return func(*args, **kwargs)
        return wrapped
    return decorate
