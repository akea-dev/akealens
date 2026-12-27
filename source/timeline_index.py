"""Shared persistent duration cache for the recorder and timeline worker."""
import json
import math
import threading
import sqlite3
import time
from contextlib import closing

from timeline_metadata import archive_stat, archive_exists, file_key, read_metadata
from recording_validation import Media, SIGNATURE_FIELDS, media_identity, plausible_duration


# The two archive consumers share validation work on cache misses. Never take
# this lock while holding the lifecycle lock or from the recorder.
validation_lock = threading.Lock()
INVALID_RETRY_SECONDS = 600


def connect_index(path, timeout=2):
    if path.is_symlink() or path.parent.is_symlink():
        raise OSError('invalid timeline index path')
    db = sqlite3.connect(path, timeout=timeout)
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('CREATE TABLE IF NOT EXISTS durations (key TEXT PRIMARY KEY, value REAL, checked REAL NOT NULL)')
        db.execute('CREATE INDEX IF NOT EXISTS durations_checked ON durations(checked)')
        # Older cache entries only checked the container duration. Upgrade once.
        if db.execute('PRAGMA user_version').fetchone()[0] < 1:
            with db:
                db.execute('BEGIN IMMEDIATE')
                if db.execute('PRAGMA user_version').fetchone()[0] < 1:
                    db.execute('DELETE FROM durations')
                    db.execute('PRAGMA user_version=1')
        db.execute('CREATE TABLE IF NOT EXISTS previews (key TEXT PRIMARY KEY, jpeg BLOB NOT NULL, checked REAL NOT NULL)')
        db.execute("""CREATE TABLE IF NOT EXISTS export_media (
            key TEXT PRIMARY KEY REFERENCES durations(key) ON DELETE CASCADE,
            device INTEGER NOT NULL, metadata TEXT NOT NULL, signature TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS coverage_media (
            key TEXT PRIMARY KEY REFERENCES durations(key) ON DELETE CASCADE,
            start REAL NOT NULL, end REAL NOT NULL)""")
        db.execute('CREATE INDEX IF NOT EXISTS coverage_media_end ON coverage_media(end)')
        db.execute("""CREATE TABLE IF NOT EXISTS episode_parts (
            key TEXT PRIMARY KEY REFERENCES durations(key) ON DELETE CASCADE,
            episode TEXT NOT NULL, part INTEGER NOT NULL, final INTEGER NOT NULL)""")
        db.execute('CREATE INDEX IF NOT EXISTS episode_order ON episode_parts(episode, part)')
        db.execute('CREATE INDEX IF NOT EXISTS coverage_start ON coverage_media(start)')
        return db
    except BaseException:
        db.close()
        raise


def discard_media(index, keys):
    """Forget exact permanent removals. Scan the bounded preview keys once per batch."""
    if not index.is_file() or index.is_symlink():
        return
    removed = set(keys)
    with closing(connect_index(index, timeout=.1)) as cache, cache:
        cache.executemany('DELETE FROM durations WHERE key=?', ((key,) for key in removed))
        obsolete = [(key,) for key, in cache.execute('SELECT key FROM previews')
                    if key.rpartition('|')[0] in removed]
        cache.executemany('DELETE FROM previews WHERE key=?', obsolete)


def current_key(path):
    if (path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink()
            or not archive_exists(path)):
        raise OSError('not a finalized regular file')
    return file_key(path)


def metadata_value(metadata):
    return json.dumps(metadata, sort_keys=True, separators=(',', ':'))


def indexed_media(db, key, identity, metadata):
    hit = db.execute(
        """SELECT value, checked, signature FROM export_media JOIN durations USING (key)
           WHERE key=? AND device=? AND metadata=?""", (key, identity[0], metadata_value(metadata))
    ).fetchone()
    if hit is None:
        return None
    seconds, checked, encoded = hit
    if seconds is None:
        return Media(None, ()) if time.time() - checked < INVALID_RETRY_SECONDS else None
    if not math.isfinite(seconds) or seconds <= 0 or not plausible_duration(metadata, seconds):
        return None
    try:
        streams = json.loads(encoded)
        if not isinstance(streams, list) or len(streams) > 2:
            return None
        if any(not isinstance(stream, list) or len(stream) != len(SIGNATURE_FIELDS) for stream in streams):
            return None
        if streams and sorted(stream[0] for stream in streams) not in (['video'], ['audio', 'video']):
            return None
        return Media(seconds, tuple(tuple(stream) for stream in streams))
    except (ValueError, TypeError):
        return None


def store_duration(index, path, key, media, metadata, identity):
    """Publish validation for the same finalized file and timeline metadata.

    Callers hold the lifecycle lock. Recorder publication can supply evidence
    only for a hard link to the original validated file.
    """
    if not media.cacheable:
        return False

    def matches():
        return current_key(path) == key and media_identity(archive_stat(path)) == identity and read_metadata(path) == metadata

    if not matches():
        return False
    with closing(connect_index(index, timeout=.1)) as db, db:
        if not matches():
            return False
        # A copied archive keeps its paths but receives new inode numbers.
        # Drop only superseded cache evidence for this validated path. The
        # primary key bounds avoid scanning an archive on every publication.
        if media.seconds:
            prefix = str(path) + '|'
            db.execute('DELETE FROM durations WHERE key>=? AND key<? AND key!=?',
                       (prefix, str(path) + '}', key))
        db.execute('INSERT OR REPLACE INTO durations VALUES (?, ?, ?)', (key, media.seconds, time.time()))
        db.execute('INSERT OR REPLACE INTO export_media VALUES (?, ?, ?, ?)',
                   (key, identity[0], metadata_value(metadata), json.dumps(media.signature)))
        if metadata:
            if metadata.get('episode_id') and media.seconds:
                db.execute('INSERT OR REPLACE INTO episode_parts VALUES (?, ?, ?, ?)',
                           (key, metadata['episode_id'], metadata['part'], metadata['final']))
            segments = metadata.get('segments') or ()
            end = max((at + seconds for at, seconds in segments),
                      default=metadata['start'] + (media.seconds or 1))
            db.execute('INSERT OR REPLACE INTO coverage_media VALUES (?, ?, ?)',
                       (key, metadata['start'], end))
    return True
