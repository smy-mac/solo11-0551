"""Offline command line for the siphon exercise."""

import argparse
import sqlite3
from pathlib import Path

from . import archive, audit, contracts, service
from .contracts import Error, dumps
from .store import Store


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Error('INPUT_INVALID', field='arguments', message=message)


def parser():
    root = Parser(description='离线渡槽倒虹吸充水与调压演练台')
    root.add_argument('--db', required=True, help='SQLite 数据库路径')
    commands = root.add_subparsers(dest='command', required=True)
    for name, description in {
        'init': '初始化数据库', 'seed': '创建场景', 'line': '推进水柱台架',
        'valves': '推进阀门台架', 'tail': '推进末端台架', 'step': '推进联合案例',
        'show': '查看场景快照', 'audit': '复算场景账本', 'archive': '归档已提交拍',
        'demo': '运行固定合成夹具',
    }.items():
        command = commands.add_parser(name, help=description, description=description)
        if name in ('seed', 'archive', *contracts.INPUTS):
            command.add_argument('--input', required=True, help='请求 JSON 文件')
        if name in ('show', 'audit'):
            command.add_argument('--scene', required=True, help='场景 ID')
        if name == 'audit':
            command.add_argument('--version', type=int, help='只核对该历史版本的前缀')
    return root


def dispatch(args):
    command = args.command
    path = args.db
    if command == 'audit':
        path = Path(path).absolute().as_uri() + '?mode=ro'
    with Store(path, uri=command == 'audit') as store:
        if command == 'init':
            return store.initialize()
        if command == 'demo':
            from .demo import run
            return run(store)
        if command == 'show':
            return service.show(store, args.scene)
        if command == 'audit':
            return audit.run(store, args.scene, args.version)
        data = contracts.read(args.input)
        if command == 'seed':
            return service.seed(store, data)
        if command == 'archive':
            return archive.archive(store, data)
        return service.advance(store, command, data)


def main():
    try:
        print(dumps(dispatch(parser().parse_args())))
    except Error as exc:
        print(dumps(dict(error=exc.code, **exc.details)))
        return 1
    except sqlite3.Error as exc:
        code = getattr(exc, 'sqlite_errorcode', 0) & 255
        error = 'BUSY' if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) else 'DATABASE_ERROR'
        print(dumps(dict(error=error, retryable=error == 'BUSY', message=str(exc))))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
