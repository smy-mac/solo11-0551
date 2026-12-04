"""Hysteretic exhaust and vacuum valve bench."""

TYPES = ('exhaust', 'vacuum')


def initial():
    return {name: dict(open=False, pending=0) for name in TYPES}


def transition(before, trigger, close, fault):
    if fault:
        return dict(open=False, pending=0, fault=True)
    if before['open']:
        return dict(open=not close, pending=0, fault=False)
    count = before['pending'] + 1 if trigger else 0
    return dict(open=count == 2, pending=0 if count == 2 else count, fault=False)


def advance(G, before, p, exhaust_fault, vacuum_fault):
    exhaust = transition(before['exhaust'], p >= 3, p <= 1, exhaust_fault)
    vacuum = transition(before['vacuum'], p <= -2, p >= 0, vacuum_fault)
    gas_out = min(2, G) if exhaust['open'] else 0
    gas_in = min(2, 6 - G + gas_out) if vacuum['open'] else 0
    diagnostic = 'VACUUM_UNRELIEVED' if p <= -2 and not gas_in else None
    return dict(G_before=G, G=G - gas_out + gas_in, p=p, before=before,
                exhaust=exhaust, vacuum=vacuum, gas_in=gas_in, gas_out=gas_out,
                diagnostic=diagnostic)
