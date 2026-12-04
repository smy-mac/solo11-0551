"""SQLite transaction boundary, device snapshots and append-only journals."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from .contracts import Error, dumps


DEVICES = {
    'segments': ('segment', 'V'), 'crown_pockets': ('G',),
    'line_state': ('Q', 'phase'), 'valves': ('type', 'open', 'pending'),
    'surge_tanks': ('T', 'numerator', 'denominator'), 'channels': ('Y',),
}
JOURNALS = {
    'events': ('event', 'operation', 'request'), 'receipts': ('result',),
    'line_steps': ('detail',), 'gas_legs': ('detail',),
    'water_legs': ('detail',), 'balances': ('detail',),
}


class Store:
    def __init__(self, path, *, uri=False):
        self.db = sqlite3.connect(path, timeout=0.5, isolation_level=None, uri=uri)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    @contextmanager
    def transaction(self, write=False):
        try:
            self.db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def initialize(self):
        with self.transaction(write=True):
            version = self.db.execute('PRAGMA user_version').fetchone()[0]
            if version == 1:
                return {'schema_version': version}
            if version != 0:
                raise Error('SCHEMA_VERSION', version=version)
            schema = Path(__file__).with_name('schema.sql').read_text(encoding='utf-8')
            for statement in schema.split(';'):
                if statement.strip():
                    self.db.execute(statement)
            self.db.execute('PRAGMA user_version=1')
        return {'schema_version': 1}

    def require_schema(self):
        if self.db.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise Error('SCHEMA_VERSION', required=1)

    def scene(self, scene):
        row = self.db.execute('SELECT * FROM scenes WHERE scene=?', (scene,)).fetchone()
        if row is None:
            raise Error('SCENE_NOT_FOUND', scene=scene)
        return row

    def rows(self, table, scene, through=None):
        if table in DEVICES:
            columns = DEVICES[table]
            order = columns[0]
        else:
            columns = ('tick', *JOURNALS[table])
            order = 'tick'
        sql = f'SELECT {", ".join(columns)} FROM {table} WHERE scene=?'
        params = (scene,)
        if through is not None:
            sql += ' AND tick<=?'
            params += (through,)
        return [dict(row) for row in self.db.execute(sql + f' ORDER BY {order}', params)]

    def devices(self, scene):
        return {table: self.rows(table, scene) for table in DEVICES}

    def put_device(self, table, scene, *values):
        columns = ('scene', *DEVICES[table])
        placeholders = ','.join('?' for _ in columns)
        keys = 2 if table in ('segments', 'valves') else 1
        setters = ','.join(f'{column}=excluded.{column}' for column in columns[keys:])
        self.db.execute(f'INSERT INTO {table} ({",".join(columns)}) VALUES ({placeholders}) '
                        f'ON CONFLICT ({",".join(columns[:keys])}) DO UPDATE SET {setters}',
                        (scene, *values))

    def at_tick(self, table, scene, tick):
        columns = ('tick', *JOURNALS[table])
        sql = f'SELECT {", ".join(columns)} FROM {table} WHERE scene=? AND tick=?'
        row = self.db.execute(sql, (scene, tick)).fetchone()
        return dict(row) if row else None

    def receipt(self, scene, tick):
        row = self.at_tick('receipts', scene, tick)
        return json.loads(row['result']) if row else None

    def journal(self, table, scene, tick, detail):
        self.db.execute(f'INSERT INTO {table} VALUES (?,?,?)', (scene, tick, dumps(detail)))
