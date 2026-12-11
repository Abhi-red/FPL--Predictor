"""Pure persistent public model-team planner (no I/O or account actions).

Selection is a practical rolling horizon: optimize a fixed 15 with weekly
legal lineups, captaincy and 15% reserve utility. It does not claim a globally
optimal sequence of future transfers. State is an immutable JSON ledger;
same-gameweek calls replay the frozen decision without spending again.
"""
from copy import deepcopy
from collections import Counter
from .manager_rules import (validate_forecast, validate_state, selling_price,
                            transfer_accounting, available_chips, settle_roster, legal_squad, recover_departed_players)
from .manager_optimizer import select, evaluate, lineup


def plan_squad(forecast, state=None):
    players, weeks = validate_forecast(forecast)
    gw = weeks[0]
    warnings = recover_departed_players(state, players, weeks)
    if state is not None:
        validate_state(state, forecast, players)
        if state['last_gameweek'] == gw:
            return dict(deepcopy(state['last_decision']), next_state=deepcopy(state))
    state = deepcopy(state)
    if state and state.get('free_hit_restore'):
        state.update(deepcopy(state.pop('free_hit_restore')))
    if state:
        gap = gw - state['last_gameweek']
        state['free_transfers'] = min(5, state['free_transfers'] + max(0, gap - 1))
    owned = {r['player_id']: r['purchase_price'] for r in state['players']} if state else {}
    sales = {i: selling_price(price, players[i]['price']) for i, price in owned.items()}
    budget = (state['bank'] + sum(sales.values())) if state else 1000
    ft = state['free_transfers'] if state else 1
    used = deepcopy(state['chips_used']) if state else []
    available = available_chips(gw, used)
    baseline = sorted(owned)
    base_points, base_utility, base_lineups = evaluate(baseline, players, weeks) if state else (0, 0, [])
    selected = select(players, weeks, budget, sales, ft)
    def transfer_cost(ids, chip=None):
        return transfer_accounting(ft, len(set(ids) - set(owned)), chip)[0] if state else 0
    score, utility, lineups = evaluate(selected, players, weeks)
    if state and legal_squad(baseline, players) and utility - transfer_cost(selected) <= base_utility + .05:
        selected, score, utility, lineups = baseline, base_points, base_utility, base_lineups
    ordinary = list(selected)
    ordinary_cost = transfer_cost(ordinary)
    chip, chip_gain, planned, chip_reason = None, 0., None, 'No chip improves this week sufficiently versus the forecast opportunities.'
    # Compare chips against the ordinary transfer plan, in net projected points.
    choices = []
    future_opportunities = []
    window_weeks = [w for w in weeks if (w - 1) // 19 == (gw - 1) // 19]
    for name in ('bench_boost', 'triple_captain'):
        if name not in available: continue
        gains = {}
        for w in window_weeks:
            regular = lineup(ordinary, players, w)
            gains[w] = lineup(ordinary, players, w, name)['points'] - regular['points']
        best_week = max(gains, key=lambda w: gains[w])
        future_opportunities.append((gains[best_week], best_week, name))
        # Initial selection may use BB/TC, especially before window expiry.
        # On a flat initial horizon preserve flexibility instead of spending
        # a chip merely because the first of several tied weeks sorts first.
        unique_initial_peak = len(window_weeks) == 1 or all(gains[gw] > gain + .01 for w, gain in gains.items() if w != gw)
        if (state or unique_initial_peak) and gains[gw] > 0 and gains[gw] >= gains[best_week] - .01:
            choices.append((gains[gw], name, ordinary))
    if state:
        if 'wildcard' in available:
            reset = select(players, weeks, budget, sales, ft, unlimited=True)
            reset_points, reset_utility, _ = evaluate(reset, players, weeks)
            gain = reset_points - (score - ordinary_cost)
            if gain > 4 and reset_utility >= utility - .01:
                choices.append((gain, 'wildcard', reset))
        if 'free_hit' in available:
            temporary = select(players, [gw], budget, sales, ft, unlimited=True)
            # Free Hit gives the pre-transfer permanent team back next week.
            fh_points = lineup(temporary, players, gw)['points'] + sum(o['points'] for o in base_lineups[1:])
            gain = fh_points - (score - ordinary_cost)
            if gain > 8:
                choices.append((gain, 'free_hit', temporary))
    if choices:
        chip_gain, chip, selected = max(choices, key=lambda item: item[0])
        planned = gw
        chip_reason = f'{chip.replace("_", " ").title()} improves net horizon scoring by {chip_gain:.2f} projected points; at most one chip is used.'
    elif future_opportunities:
        best = max(future_opportunities, key=lambda item: item[0])
        if best[0] > 0:
            planned = best[1]
            chip_reason = f'Hold: {best[2].replace("_", " ")} has its best visible opportunity in GW{planned} ({best[0]:.2f} extra points). Future forecasts remain scenarios.'
    if not legal_squad(selected, players): raise ValueError('solver returned illegal squad')
    points, selection_utility, selected_lineups = evaluate(selected, players, weeks)
    now = lineup(selected, players, gw, chip)
    future_points = sum(o['points'] for o in selected_lineups[1:])
    if chip == 'free_hit': future_points = sum(o['points'] for o in base_lineups[1:])
    total_horizon = now['points'] + future_points
    incoming = sorted(set(selected) - set(owned)) if state else []
    outgoing = sorted(set(owned) - set(selected)) if state else []
    cost, ft_next = transfer_accounting(ft, len(incoming), chip) if state else (0, 1)
    roster, bank, restore = settle_roster(state, selected, players, chip)
    if chip: used.append(dict(chip=chip, gameweek=gw))
    bench_order = {i: n + 1 for n, i in enumerate(now['bench'])}
    def view(i):
        p, row = players[i], players[i]['weeks'][gw]
        return dict(player_id=i, web_name=p['web_name'], position=p['position'], team=p['team'],
                    price=round(p['price'] / 10, 1), predicted_points=round(row['expected_points'], 3),
                    play_probability=row['play_probability'], expected_minutes=row['expected_minutes'],
                    horizon_points=round(sum(p['weeks'][w]['expected_points'] for w in weeks), 3),
                    in_xi=i in now['xi'], is_captain=i == now['captain'], is_vice=i == now['vice'],
                    bench_order=bench_order.get(i), opponent_team=row.get('opponent_team'), was_home=row.get('was_home'))
    transfers = []
    for pos in ('GK', 'DEF', 'MID', 'FWD'):
        outs = [i for i in outgoing if players[i]['position'] == pos]
        ins = [i for i in incoming if players[i]['position'] == pos]
        transfers.extend(dict(out=view(o), **{'in': view(i)}) for o, i in zip(outs, ins))
    # Ranked legal single swaps, including a watchlist on the initial selection.
    target_base = baseline if state else selected
    target_cash = state['bank'] if state else bank
    target_purchase = owned if state else {r['player_id']: r['purchase_price'] for r in roster}
    target_clubs = Counter(players[i]['team'] for i in target_base)
    targets = []
    for out in target_base:
        sale = selling_price(target_purchase[out], players[out]['price'])
        for candidate in players:
            p = players[candidate]
            if candidate in target_base or p['position'] != players[out]['position']: continue
            if not legal_squad([candidate if i == out else i for i in target_base], players): continue
            if target_clubs[p['team']] - (p['team'] == players[out]['team']) >= 3: continue
            gain_horizon = sum(p['weeks'][w]['expected_points'] - players[out]['weeks'][w]['expected_points'] for w in weeks)
            if gain_horizon <= 0: continue
            delta = p['price'] - sale
            targets.append(dict(out=view(out), **{'in': view(candidate)}, cost=round(delta / 10, 1),
                                gain_next=round(p['weeks'][gw]['expected_points'] - players[out]['weeks'][gw]['expected_points'], 3),
                                gain_horizon=round(gain_horizon, 3), affordable=delta <= target_cash,
                                reason='Individual projection gain before lineup effects; transfers are selected jointly and hits charged separately.'))
    targets.sort(key=lambda r: (not r['affordable'], -r['gain_horizon'], r['cost']))
    # Re-score the shortlist as legal whole-team swaps. These are NET gains,
    # including a possible single-transfer hit, never bench points as free scoring.
    target_baseline_points, _, target_lineups = evaluate(target_base, players, weeks)
    for target in targets[:36]:
        out_id, in_id = target['out']['player_id'], target['in']['player_id']
        hypothetical = [in_id if i == out_id else i for i in target_base]
        changed_points, _, changed_lineups = evaluate(hypothetical, players, weeks)
        hit = 4 if state and ft == 0 else 0
        target['player_projection_gain_horizon'] = target['gain_horizon']
        target['gain_horizon'] = round(changed_points - target_baseline_points - hit, 3)
        target['gain_next'] = round(changed_lineups[0]['points'] - target_lineups[0]['points'] - hit, 3)
        target['transfer_cost'] = hit
        target['reason'] = 'Net team scoring change for this legal single swap, including any four-point hit; six-week fixed-squad scenario.'
    targets = targets[:36]
    targets.sort(key=lambda r: (not r['affordable'], -r['gain_horizon'], r['cost']))
    base_next = base_lineups[0]['points'] if state else 0
    manager = dict(status='initial_selection' if not state else ('transferred' if incoming else 'held'),
                   started_gameweek=state['started_gameweek'] if state else gw, horizon_gameweeks=weeks,
                   bank=round(bank / 10, 1), free_transfers=ft, free_transfers_next=ft_next,
                   transfer_cost=cost, baseline_points=round(base_next, 3), projected_points=round(now['points'] - cost, 3),
                   projected_gain=round(now['points'] - cost - base_next, 3),
                   baseline_horizon_points=round(base_points, 3), horizon_points=round(total_horizon - cost, 3),
                   horizon_gain=round(total_horizon - cost - base_points, 3), transfers=transfers, targets=targets[:12],
                   chip=dict(recommended=chip, reason=chip_reason, projected_gain=round(chip_gain, 3), planned_gameweek=planned),
                   chips_remaining=available_chips(gw, used), bench_points=round(now['bench_points'], 3),
                   bench_expected_contribution=round(now['bench_points'] if chip == 'bench_boost' else now['bench_contribution'], 3),
                   selection_utility=round(selection_utility, 3),
                   method='Fixed-squad rolling horizon with weekly legal XIs/captains; 15% reserve utility is not scoring. Conservative same-position autosubs and independent captain/vice availability; candidate pool is bounded, not global multiweek optimal.',
                   hit_handling='Four points per transfer beyond free allowance; subtracted once from projected_points and horizon_points. Squad predicted_points is gross scoring.',
                   decision_generated_at=forecast.get('generated_at'), warnings=warnings)
    xi = [view(i) for i in now['xi']]
    bench = [view(i) for i in now['bench']]
    squad = dict(season=forecast['season'], gameweek=gw, generated_at=forecast.get('generated_at'),
                 formation='-'.join(str(sum(v['position'] == pos for v in xi)) for pos in ('DEF', 'MID', 'FWD')),
                 total_cost=round(sum(players[i]['price'] for i in selected) / 10, 1), predicted_points=round(now['points'], 3),
                 xi=xi, bench=bench, squad=xi + bench, captain=view(now['captain']), vice=view(now['vice']), manager=manager)
    next_state = dict(schema_version=1, season=forecast['season'], started_gameweek=manager['started_gameweek'],
                      last_gameweek=gw, bank=bank, free_transfers=ft_next, players=roster, chips_used=used,
                      last_decision=dict(squad=deepcopy(squad), manager=deepcopy(manager)))
    if restore: next_state['free_hit_restore'] = deepcopy(restore)
    return dict(squad=squad, manager=manager, next_state=next_state)
