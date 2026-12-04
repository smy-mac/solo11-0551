"""One-second water-column transitions in litres and teaching pressure codes."""

PHASES = ('FILLING', 'DELIVERY', 'OUTAGE', 'REFILL')


def pressure(V, Q, U):
    return V[1] - 4 + Q + (1 if U else -6)


def advance(V, G, Q, phase, U, gas_in, gas_out):
    G1 = G - gas_out + gas_in
    capacity = 6 - G1
    proposed = Q + (2 if U else -2)
    R = max(0, min(proposed, capacity))
    H = 3 * (R - Q)
    full = [v == 6 for v in V]
    i = min(U, 6 - V[0])
    j = min(R, 6 - V[1]) if full[0] else 0
    l = min(R, 6 - V[2]) if full[1] else 0
    m = R if full[2] else 0
    V1 = [V[0] + i - j, V[1] + j - l, V[2] + l - m]
    return dict(V_before=V, V=V1, G_before=G, G=G1, A=100 * capacity,
                capacity=capacity, section_limited=proposed > capacity,
                section_at_limit=R == capacity, Q_before=Q, R=R, H=H,
                phase_before=phase,
                full=full, i=i, j=j, l=l, m=m, gas_in=gas_in, gas_out=gas_out)


def next_phase(phase, U, m):
    if not U:
        return 'OUTAGE'
    if m:
        return 'DELIVERY'
    if phase in ('OUTAGE', 'REFILL'):
        return 'REFILL'
    return 'FILLING'
