"""Surge tank exchange followed by channel delivery and spill."""

from fractions import Fraction


def pressure(T):
    value = Fraction(20, 5 - T)
    return dict(numerator=value.numerator, denominator=value.denominator)


def advance(T, Y, m, H, D, tank_bypass):
    a = min(m, 3 - T, H // 3) if not tank_bypass and H > 0 else 0
    b = min(T, -H // 3) if not tank_bypass and H < 0 else 0
    T1 = T + a - b
    B = Y + m - a + b
    w = min(D, B)
    o = max(0, B - w - 5)
    state = 'BYPASSED' if tank_bypass else 'IDLE'
    if a:
        state = 'ABSORBING'
    elif b:
        state = 'RELEASING'
    return dict(T_before=T, Y_before=Y, m=m, H=H, D=D, a=a, b=b, T=T1,
                Pt=pressure(T1), Hr=H - 3 * a + 3 * b, tank_state=state,
                B=B, w=w, deficit=D - w, o=o, Y=B - w - o)
