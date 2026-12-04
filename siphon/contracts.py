"""Strict JSON input and canonical request contracts."""

import json
import re

from .line import PHASES


class Error(Exception):
    def __init__(self, code, **details):
        super().__init__(code)
        self.code = code
        self.details = details


def invalid(field):
    raise Error('INPUT_INVALID', field=field)


def dumps(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            invalid(key)
        result[key] = value
    return result


def read(path):
    try:
        with open(path, encoding='utf-8') as source:
            return json.load(source, object_pairs_hook=pairs, parse_constant=invalid)
    except (OSError, ValueError, RecursionError):
        invalid('input')


def fields(value, required, defaults=None):
    defaults = defaults or {}
    if type(value) is not dict:
        invalid('object')
    difference = (set(required) - value.keys()) | (value.keys() - set(required) - defaults.keys())
    if difference:
        invalid(sorted(difference)[0])
    return defaults | value


def integer(value, key, low, high):
    if type(value[key]) is not int or not low <= value[key] <= high:
        invalid(key)


def identifier(value, key):
    if type(value) is not str or re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value) is None:
        invalid(key)
    return value


MODES = ('line', 'valves', 'tail', 'joint')
FAULTS = dict(exhaust_fault=False, vacuum_fault=False)
BYPASS = dict(tank_bypass=False)


def seed(value):
    value = fields(value, ('scene', 'mode', 'limit', 'initial'))
    identifier(value['scene'], 'scene')
    mode = value['mode']
    if mode not in MODES:
        invalid('mode')
    integer(value, 'limit', 1, 256)
    required = []
    defaults = {}
    if mode in ('line', 'joint'):
        required += ['V', 'G', 'Q']
        defaults['phase'] = 'FILLING'
    if mode == 'valves':
        required += ['G']
    if mode in ('tail', 'joint'):
        required += ['T', 'Y']
    initial = fields(value['initial'], required, defaults)
    for key, limit in [('G', 6), ('T', 3), ('Y', 5)]:
        if key in initial:
            integer(initial, key, 0, limit)
    if 'V' in initial:
        V = initial['V']
        if type(V) is not list or len(V) != 3 or any(type(v) is not int or not 0 <= v <= 6 for v in V):
            invalid('V')
        integer(initial, 'Q', 0, 6 - initial['G'])
        if initial['phase'] not in PHASES:
            invalid('phase')
    return value | dict(initial=initial)


INPUTS = {
    'step': (dict(U=(0, 6), D=(0, 6)), FAULTS | BYPASS),
    'line': (dict(U=(0, 6), gas_in=(0, 2), gas_out=(0, 2)), {}),
    'valves': (dict(p=(-10, 9)), FAULTS),
    'tail': (dict(m=(0, 6), H=(-18, 18), D=(0, 6)), BYPASS),
}


def request(operation, value):
    bounds, defaults = INPUTS[operation]
    value = fields(value, ('scene', 'event', 'expected_version', 'tick', *bounds), defaults)
    for key in ('scene', 'event'):
        identifier(value[key], key)
    for key, minimum in [('expected_version', 0), ('tick', 1)]:
        if type(value[key]) is not int or value[key] < minimum:
            invalid(key)
    for key in bounds:
        if type(value[key]) is not int:
            invalid(key)
    for key in defaults:
        if type(value[key]) is not bool:
            invalid(key)
    return value


def check_bounds(operation, value):
    for key, (low, high) in INPUTS[operation][0].items():
        integer(value, key, low, high)
    if operation == 'tail' and value['H'] % 3:
        invalid('H')
