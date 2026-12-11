"""Bounded rolling-horizon selection and fixed-squad scoring.

The MILP uses 15% bench projection as reserve/rotation utility, not points
scored. Reported scoring includes conservative same-position autosubs and
captain-to-vice fallback (independent appearances). Future transfers are not
assumed: a fixed squad is lined up anew in each forecast week.
"""
from itertools import product
import pulp
from .manager_rules import POSITIONS


def lineup(ids, players, week, chip=None):
    rows = {i: players[i]['weeks'][week] for i in ids}
    points = {i: rows[i]['expected_points'] for i in ids}
    groups = {p: sorted((i for i in ids if players[i]['position'] == p), key=lambda i: (-points[i], i)) for p in POSITIONS}
    options = []
    for d, m, f in product(range(3, 6), range(2, 6), range(1, 4)):
        if d + m + f != 10: continue
        xi = groups['GK'][:1] + groups['DEF'][:d] + groups['MID'][:m] + groups['FWD'][:f]
        if len(xi) != 11: continue
        # Expectations are already unconditional. If captain misses out,
        # the independent vice expectation supplies the additional multiplier.
        cap, vice = max(((c, v) for c in xi for v in xi if c != v),
                        key=lambda pair: (points[pair[0]] + (1 - rows[pair[0]]['play_probability']) * points[pair[1]],
                                          -pair[0], -pair[1]))
        bench = sorted(set(ids) - set(xi), key=lambda i: (players[i]['position'] == 'GK', -points[i], i))
        # Same-position replacement is a conservative legal subset of FPL autosubs.
        contribution = 0.
        for pos in POSITIONS:
            vacancies = [1.]
            for i in xi:
                if players[i]['position'] != pos: continue
                q = rows[i]['play_probability']
                new = [0.] * (len(vacancies) + 1)
                for n, probability in enumerate(vacancies):
                    new[n] += probability * q
                    new[n + 1] += probability * (1 - q)
                vacancies = new
            for i in bench:
                if players[i]['position'] != pos: continue
                contribution += points[i] * sum(vacancies[1:])
                q = rows[i]['play_probability']
                new = [0.] * len(vacancies)
                for n, probability in enumerate(vacancies):
                    new[n] += probability * (1 - q)
                    new[max(0, n - 1)] += probability * q
                vacancies = new
        captain_extra = points[cap] + (1 - rows[cap]['play_probability']) * points[vice]
        base = sum(points[i] for i in xi) + contribution + captain_extra
        bench_points = sum(points[i] for i in bench)
        if chip == 'bench_boost': base += bench_points - contribution
        if chip == 'triple_captain': base += captain_extra
        options.append(dict(xi=xi, bench=bench, captain=cap, vice=vice, points=base,
                            bench_points=bench_points, bench_contribution=contribution,
                            captain_extra=captain_extra))
    return max(options, key=lambda o: o['points'])


def evaluate(ids, players, weeks):
    lineups = [lineup(ids, players, w) for w in weeks]
    points = sum(o['points'] for o in lineups)
    utility = points + .15 * sum(o['bench_points'] - o['bench_contribution'] for o in lineups)
    return points, utility, lineups


def select(players, weeks, budget, owned=None, free_transfers=0, unlimited=False):
    owned = owned or {}
    def quality(i): return sum(players[i]['weeks'][w]['expected_points'] for w in weeks)
    # Keep strong options and budget enablers; retain every owned player.
    pool = set(owned)
    for position in POSITIONS:
        group = [i for i in players if players[i]['position'] == position]
        playing = [i for i in group if any(players[i]['weeks'][w]['play_probability'] > .25 for w in weeks)]
        eligible = playing if len(playing) >= POSITIONS[position] else group
        pool.update(sorted(eligible, key=lambda i: (-quality(i), i))[:28])
        pool.update(sorted(eligible, key=lambda i: (players[i]['price'], -quality(i), i))[:12])
    ids = sorted(pool)
    problem = pulp.LpProblem('persistent_squad', pulp.LpMaximize)
    squad = pulp.LpVariable.dicts('s', ids, cat='Binary')
    problem += pulp.lpSum(squad.values()) == 15
    for pos, count in POSITIONS.items():
        problem += pulp.lpSum(squad[i] for i in ids if players[i]['position'] == pos) == count
    for team in {players[i]['team'] for i in ids}:
        problem += pulp.lpSum(squad[i] for i in ids if players[i]['team'] == team) <= 3
    costs = {i: owned.get(i, players[i]['price']) for i in ids}
    problem += pulp.lpSum(costs[i] * squad[i] for i in ids) <= budget
    objective = .15 * pulp.lpSum(quality(i) * squad[i] for i in ids)
    for w in weeks:
        xi = pulp.LpVariable.dicts(f'x{w}', ids, cat='Binary')
        cap = pulp.LpVariable.dicts(f'c{w}', ids, cat='Binary')
        problem += pulp.lpSum(xi.values()) == 11
        problem += pulp.lpSum(cap.values()) == 1
        for pos, low, high in [('GK', 1, 1), ('DEF', 3, 5), ('MID', 2, 5), ('FWD', 1, 3)]:
            expr = pulp.lpSum(xi[i] for i in ids if players[i]['position'] == pos)
            problem += expr >= low
            problem += expr <= high
        for i in ids:
            problem += xi[i] <= squad[i]
            problem += cap[i] <= xi[i]
        objective += pulp.lpSum(players[i]['weeks'][w]['expected_points'] * (.85 * xi[i] + cap[i]) for i in ids)
    if owned:
        transfers = 15 - pulp.lpSum(squad[i] for i in owned)
        objective -= .05 * transfers
        if not unlimited:
            hits = pulp.LpVariable('chargeable_transfers', lowBound=0, cat='Integer')
            problem += hits >= transfers - free_transfers
            objective -= 4 * hits
    problem += objective
    status = problem.solve(pulp.PULP_CBC_CMD(msg=False, timeLimit=20, gapRel=.001))
    if pulp.LpStatus[status] != 'Optimal':
        raise ValueError(f'no feasible budgeted squad ({pulp.LpStatus[status]})')
    return [i for i in ids if squad[i].value() > .5]
