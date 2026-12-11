import copy
import math
from collections import Counter

import pytest
from optimize.manager import plan_squad
from optimize.manager_rules import selling_price, transfer_accounting, available_chips


def forecast(gw=8):
    players = []
    for position, count in [('GK', 5), ('DEF', 10), ('MID', 10), ('FWD', 6)]:
        for j in range(count):
            pid = len(players) + 1
            players.append(dict(player_id=pid, web_name=f'P{pid}', position=position,
                                team=(pid % 10) + 1, price=50,
                                projections=[dict(gameweek=w, expected_points=4 + j / 10,
                                                  play_probability=1., expected_minutes=90., fixture_count=1)
                                             for w in range(gw, min(39, gw + 6))]))
    return dict(season='2026-27', gameweek=gw, generated_at='2026-12-01T00:00:00Z',
                horizon_gameweeks=list(range(gw, min(39, gw + 6))), players=players)


def no_chips(state):
    state = copy.deepcopy(state)
    state['chips_used'] = [dict(chip=c, gameweek=n) for n, c in enumerate(('wildcard', 'free_hit', 'bench_boost', 'triple_captain'), 1)]
    return state


def test_fresh_has_legal_budgeted_playing_squad_and_no_reset_chip():
    f = forecast()
    for p in f['players'][::4]:
        p['price'] = 35
        for row in p['projections']:
            row.update(expected_points=0, play_probability=0, expected_minutes=0)
    result = plan_squad(f)
    s, m, state = (result[k] for k in ('squad', 'manager', 'next_state'))
    assert Counter(p['position'] for p in s['squad']) == dict(GK=2, DEF=5, MID=5, FWD=3)
    assert len(s['xi']) == 11 and len(s['bench']) == 4
    assert max(Counter(p['team'] for p in s['squad']).values()) <= 3
    assert sum(p['price'] for p in s['squad']) <= 100
    assert all(p['play_probability'] > 0 for p in s['bench'])
    assert m['chip']['recommended'] not in ('wildcard', 'free_hit')
    assert state['bank'] + sum(round(p['price'] * 10) for p in s['squad']) == 1000
    assert m['bench_points'] > 0 and m['bench_expected_contribution'] == 0
    assert s['predicted_points'] == pytest.approx(sum(p['predicted_points'] for p in s['xi']) + s['captain']['predicted_points'], abs=.03)


def test_prices_free_transfers_and_hits():
    assert selling_price(50, 55) == 52
    assert selling_price(50, 49) == 49
    assert transfer_accounting(5, 0) == (0, 5)
    assert transfer_accounting(2, 1) == (0, 2)
    assert transfer_accounting(1, 3) == (8, 1)
    assert transfer_accounting(4, 10, chip='wildcard') == (0, 5)


def test_replay_is_exact_and_does_not_mutate_input():
    f = forecast()
    first = plan_squad(f)
    before = copy.deepcopy(first['next_state'])
    replay = plan_squad(f, before)
    assert replay == first
    assert before == first['next_state']


def test_hold_and_free_transfer_with_profit_and_ranked_targets():
    f = forecast()
    first = plan_squad(f)
    state = no_chips(first['next_state'])
    held = {p['player_id'] for p in state['players']}
    f2 = forecast(9)
    steady = plan_squad(f2, state)
    assert not steady['manager']['transfers']
    assert steady['manager']['free_transfers_next'] == 2
    candidate = next(p for p in f2['players'] if p['player_id'] not in held and p['position'] == 'MID')
    candidate['price'] = 55
    for row in candidate['projections']:
        row['expected_points'] = 20
    improved = plan_squad(f2, state)
    assert candidate['player_id'] in {p['player_id'] for p in improved['squad']['squad']}
    assert improved['manager']['horizon_gain'] > 0
    assert improved['manager']['targets']
    assert improved['next_state']['bank'] == state['bank'] - 5
    assert improved['manager']['transfer_cost'] == 0


def test_chip_windows_and_no_consecutive_free_hits():
    used = [dict(chip='free_hit', gameweek=18), dict(chip='wildcard', gameweek=2)]
    assert 'wildcard' not in available_chips(19, used)
    assert 'free_hit' not in available_chips(19, used)
    assert set(available_chips(20, used)) == {'wildcard', 'free_hit', 'triple_captain', 'bench_boost'}
    assert 'free_hit' not in available_chips(20, [dict(chip='free_hit', gameweek=19)])


@pytest.mark.parametrize('change', ['nan', 'probability', 'price', 'duplicate', 'missing_week'])
def test_malformed_forecasts_rejected(change):
    f = forecast()
    if change == 'nan': f['players'][0]['projections'][0]['expected_points'] = math.nan
    if change == 'probability': f['players'][0]['projections'][0]['play_probability'] = 1.1
    if change == 'price': f['players'][0]['price'] = 50.5
    if change == 'duplicate': f['players'].append(copy.deepcopy(f['players'][0]))
    if change == 'missing_week': f['players'][0]['projections'] = []
    with pytest.raises(ValueError): plan_squad(f)


def test_stale_state_or_season_is_explicit_and_missing_owned_player_rejected():
    f = forecast()
    state = plan_squad(f)['next_state']
    for broken in (dict(state, season='2025-26'), dict(state, last_gameweek=9), dict(state, bank=-1)):
        with pytest.raises(ValueError): plan_squad(f, broken)
    f2 = forecast(9)
    owned = state['players'][0]['player_id']
    f2['players'] = [p for p in f2['players'] if p['player_id'] != owned]
    removed = plan_squad(f2, no_chips(state))
    assert removed['manager']['warnings']
    assert owned not in {p['player_id'] for p in removed['next_state']['players']}


def test_bench_boost_counts_all_fifteen_and_triple_captain_adds_one_extra():
    from optimize.manager_optimizer import lineup
    f = forecast()
    result = plan_squad(f)
    ids = [p['player_id'] for p in result['squad']['squad']]
    players = {p['player_id']: dict(p, weeks={r['gameweek']: r for r in p['projections']}) for p in f['players']}
    ordinary = lineup(ids, players, 8)
    boost = lineup(ids, players, 8, 'bench_boost')
    triple = lineup(ids, players, 8, 'triple_captain')
    total = sum(players[i]['weeks'][8]['expected_points'] for i in ids)
    assert boost['points'] == pytest.approx(total + boost['captain_extra'])
    assert triple['points'] == pytest.approx(ordinary['points'] + ordinary['captain_extra'])


def test_unconditional_points_not_multiplied_by_appearance_again():
    from optimize.manager_optimizer import lineup
    f = forecast()
    result = plan_squad(f)
    ids = [p['player_id'] for p in result['squad']['squad']]
    players = {p['player_id']: dict(p, weeks={r['gameweek']: r for r in p['projections']}) for p in f['players']}
    for i in ids:
        players[i]['weeks'][8].update(play_probability=.5, expected_points=4)
    scored = lineup(ids, players, 8)
    assert scored['points'] >= 11 * 4 + 4
    assert scored['bench_contribution'] > 0


def test_restore_and_permanent_ownership_price_accounting():
    from optimize.manager_rules import settle_roster
    f = forecast()
    first = plan_squad(f)
    state = first['next_state']
    players = {p['player_id']: p for p in f['players']}
    ids = [p['player_id'] for p in state['players']]
    out = next(i for i in ids if players[i]['position'] == 'MID')
    incoming = next(i for i in players if i not in ids and players[i]['position'] == 'MID')
    players[out]['price'] = 55
    players[incoming]['price'] = 54
    ids[ids.index(out)] = incoming
    roster, bank, restore = settle_roster(state, ids, players, 'free_hit')
    assert restore == dict(players=state['players'], bank=state['bank'])
    assert bank == state['bank'] + 52 - 54
    assert next(p['purchase_price'] for p in roster if p['player_id'] == incoming) == 54
    _, _, permanent = settle_roster(state, ids, players, 'wildcard')
    assert permanent is None


def test_chip_opportunity_deferred_to_better_future_week_and_used_at_peak():
    f = forecast()
    first = plan_squad(f)
    state = first['next_state']
    f2 = forecast(9)
    for p in f2['players']:
        for row in p['projections']:
            row['expected_points'] = 15 if row['gameweek'] == 10 else 2
    deferred = plan_squad(f2, state)
    assert deferred['manager']['chip']['recommended'] is None
    assert deferred['manager']['chip']['planned_gameweek'] == 10
    f3 = forecast(10)
    for p in f3['players']:
        for row in p['projections']:
            row['expected_points'] = 15 if row['gameweek'] == 10 else 2
    peak = plan_squad(f3, deferred['next_state'])
    assert peak['manager']['chip']['recommended'] == 'bench_boost'
    assert peak['manager']['bench_points'] == pytest.approx(60)
    assert peak['manager']['bench_expected_contribution'] == pytest.approx(60)
    assert peak['next_state']['chips_used'][-1] == dict(chip='bench_boost', gameweek=10)



def only_chip(state, chip):
    state = copy.deepcopy(state)
    state['chips_used'] = [dict(chip=c, gameweek=n) for n, c in enumerate(('wildcard', 'free_hit', 'bench_boost', 'triple_captain'), 1) if c != chip]
    return state


def test_free_hit_reverts_entire_roster_purchase_prices_and_bank_next_week():
    f = forecast()
    state = only_chip(plan_squad(f)['next_state'], 'free_hit')
    original = copy.deepcopy(state)
    owned = {p['player_id'] for p in state['players']}
    f2 = forecast(9)
    for p in f2['players']:
        for row in p['projections']:
            row['expected_points'] = (0 if p['player_id'] in owned else 30) if row['gameweek'] == 9 else (8 if p['player_id'] in owned else 0)
    temporary = plan_squad(f2, state)
    assert temporary['manager']['chip']['recommended'] == 'free_hit'
    assert temporary['next_state']['free_hit_restore'] == dict(players=original['players'], bank=original['bank'])
    assert plan_squad(f2, temporary['next_state']) == temporary
    f3 = forecast(10)
    for p in f3['players']:
        for row in p['projections']: row['expected_points'] = 8 if p['player_id'] in owned else 0
    restored = plan_squad(f3, temporary['next_state'])
    assert restored['next_state']['players'] == original['players']
    assert restored['next_state']['bank'] == original['bank']
    assert 'free_hit_restore' not in restored['next_state']
    assert restored['manager']['chip']['recommended'] is None


def test_wildcard_keeps_new_squad_permanently_and_retains_banked_transfers():
    f = forecast()
    state = only_chip(plan_squad(f)['next_state'], 'wildcard')
    state['free_transfers'] = 3
    owned = {p['player_id'] for p in state['players']}
    f2 = forecast(9)
    for p in f2['players']:
        for row in p['projections']: row['expected_points'] = .1 if p['player_id'] in owned else 20
    changed = plan_squad(f2, state)
    assert changed['manager']['chip']['recommended'] == 'wildcard'
    assert changed['manager']['transfer_cost'] == 0
    assert changed['next_state']['free_transfers'] == 4
    assert 'free_hit_restore' not in changed['next_state']
    assert len(changed['manager']['transfers']) > 3
    f3 = copy.deepcopy(f2)
    f3['gameweek'] = 10
    f3['horizon_gameweeks'] = list(range(10, 16))
    for p in f3['players']:
        p['projections'] = [dict(r, gameweek=10+n) for n, r in enumerate(p['projections'])]
    continued = plan_squad(f3, changed['next_state'])
    assert continued['next_state']['players'] == changed['next_state']['players']
    assert continued['next_state']['free_transfers'] == 5


def test_no_targets_is_a_safe_report_not_a_failure():
    f = forecast()
    first = plan_squad(f)
    chosen = {p['player_id'] for p in first['next_state']['players']}
    f2 = forecast(9)
    f2['players'] = [p for p in f2['players'] if p['player_id'] in chosen]
    result = plan_squad(f2, no_chips(first['next_state']))
    assert result['manager']['targets'] == []
    assert result['manager']['status'] == 'held'



def test_initial_team_advises_future_chip_opportunity_without_spending_chip():
    f = forecast()
    for p in f['players']:
        for row in p['projections']:
            row['expected_points'] = 20 if row['gameweek'] == 10 else 2
    result = plan_squad(f)
    assert result['manager']['chip']['recommended'] is None
    assert result['manager']['chip']['planned_gameweek'] == 10
    assert result['next_state']['chips_used'] == []


def test_new_window_restores_chip_set_and_previous_window_opportunity_expires():
    state = plan_squad(forecast(18))['next_state']
    state['chips_used'] = [dict(chip=c, gameweek=n) for n, c in enumerate(('wildcard', 'free_hit', 'bench_boost', 'triple_captain'), 1)]
    f19 = forecast(19)
    for p in f19['players']:
        for row in p['projections']:
            row['expected_points'] = 30 if row['gameweek'] == 20 else 1
    expired = plan_squad(f19, state)
    assert expired['manager']['chips_remaining'] == []
    assert expired['manager']['chip']['planned_gameweek'] is None
    f20 = forecast(20)
    for p in f20['players']:
        for row in p['projections']: row['expected_points'] = 30 if row['gameweek'] == 20 else 1
    renewed = plan_squad(f20, expired['next_state'])
    assert renewed['manager']['chip']['recommended'] == 'bench_boost'
    assert plan_squad(f20, renewed['next_state']) == renewed


def test_triple_captain_lifecycle_and_same_week_replay():
    state = only_chip(plan_squad(forecast())['next_state'], 'triple_captain')
    f = forecast(9)
    owned = {p['player_id'] for p in state['players']}
    star = next(p for p in f['players'] if p['player_id'] in owned and p['position'] == 'MID')
    star['projections'][0]['expected_points'] = 30
    result = plan_squad(f, state)
    assert result['manager']['chip']['recommended'] == 'triple_captain'
    assert result['manager']['chip']['projected_gain'] == 30
    assert result['next_state']['chips_used'][-1] == dict(chip='triple_captain', gameweek=9)
    assert plan_squad(f, result['next_state']) == result


def test_missing_owned_player_without_archived_identity_fails_explicitly():
    f = forecast()
    state = plan_squad(f)['next_state']
    missing = state['players'][0]['player_id']
    state['players'][0] = dict(player_id=missing, purchase_price=50)
    state['last_decision']['squad']['squad'] = []
    f2 = forecast(9)
    f2['players'] = [p for p in f2['players'] if p['player_id'] != missing]
    with pytest.raises(ValueError, match='absent'):
        plan_squad(f2, state)


def test_exact_integer_budget_boundary_and_infeasible_extra_tenth():
    f = forecast()
    chosen = {p['player_id'] for p in plan_squad(f)['squad']['squad']}
    f['players'] = [p for p in f['players'] if p['player_id'] in chosen]
    for p in f['players']: p['price'] = 65
    f['players'][-1]['price'] = 90
    exact = plan_squad(f)
    assert exact['squad']['total_cost'] == 100
    assert exact['next_state']['bank'] == 0
    f['players'][-1]['price'] = 91
    with pytest.raises(ValueError, match='feasible'):
        plan_squad(f)


def test_actual_multiple_transfer_hit_is_subtracted_once_from_horizon():
    f = forecast()
    state = no_chips(plan_squad(f)['next_state'])
    state['free_transfers'] = 1
    owned = {p['player_id'] for p in state['players']}
    f2 = forecast(9)
    newcomers = [p for p in f2['players'] if p['position'] == 'MID' and p['player_id'] not in owned][:2]
    for p in newcomers:
        for row in p['projections']: row['expected_points'] = 40
    result = plan_squad(f2, state)
    assert len(result['manager']['transfers']) == 2
    assert result['manager']['transfer_cost'] == 4
    assert result['manager']['free_transfers_next'] == 1
    assert result['manager']['projected_points'] == pytest.approx(result['squad']['predicted_points'] - 4)
    from optimize.manager_optimizer import evaluate
    ids = [p['player_id'] for p in result['squad']['squad']]
    players = {p['player_id']: dict(p, weeks={r['gameweek']: r for r in p['projections']}) for p in f2['players']}
    gross, _, _ = evaluate(ids, players, f2['horizon_gameweeks'])
    assert result['manager']['horizon_points'] == pytest.approx(gross - 4, abs=.001)


def test_six_week_selection_rejects_short_one_week_spike():
    f = forecast()
    selected = {p['player_id'] for p in plan_squad(f)['squad']['squad']}
    f['players'] = [p for p in f['players'] if p['player_id'] in selected]
    for p in f['players']:
        for row in p['projections']: row['expected_points'] = 10 if p['position'] == 'MID' else 1
    replacement = copy.deepcopy(next(p for p in f['players'] if p['position'] == 'MID'))
    replacement.update(player_id=999, web_name='One week spike', team=99)
    for row in replacement['projections']: row['expected_points'] = 20 if row['gameweek'] == 8 else 0
    f['players'].append(replacement)
    result = plan_squad(f)
    assert 999 not in {p['player_id'] for p in result['squad']['squad']}



def test_captain_pair_maximizes_fallback_expectation_without_double_discount():
    from optimize.manager_optimizer import lineup
    f = forecast()
    ids = [p['player_id'] for p in plan_squad(f)['squad']['squad']]
    players = {p['player_id']: dict(p, weeks={r['gameweek']: r for r in p['projections']}) for p in f['players']}
    for i in ids: players[i]['weeks'][8].update(expected_points=2, play_probability=1.)
    midfielders = [i for i in ids if players[i]['position'] == 'MID']
    reliable, upside = midfielders[:2]
    players[reliable]['weeks'][8].update(expected_points=10, play_probability=1.)
    players[upside]['weeks'][8].update(expected_points=9, play_probability=.2)
    regular = lineup(ids, players, 8)
    assert regular['captain'] == upside
    assert regular['vice'] == reliable
    assert regular['captain_extra'] == pytest.approx(17)
    triple = lineup(ids, players, 8, 'triple_captain')
    assert triple['points'] - regular['points'] == pytest.approx(17)
    boost = lineup(ids, players, 8, 'bench_boost')
    assert boost['points'] == pytest.approx(sum(players[i]['weeks'][8]['expected_points'] for i in ids) + 17)


def test_real_club_transfer_over_cap_repairs_owned_roster_instead_of_rejecting():
    f = forecast()
    state = no_chips(plan_squad(f)['next_state'])
    state['free_transfers'] = 0
    owned = {p['player_id'] for p in state['players']}
    f2 = forecast(9)
    owned_players = [p for p in f2['players'] if p['player_id'] in owned]
    target_team = owned_players[0]['team']
    members = [p for p in owned_players if p['team'] == target_team]
    for p in [p for p in owned_players if p['team'] != target_team][:4-len(members)]: p['team'] = target_team
    assert sum(p['team'] == target_team for p in owned_players) == 4
    result = plan_squad(f2, state)
    assert max(Counter(p['team'] for p in result['squad']['squad']).values()) <= 3
    assert len(result['manager']['transfers']) >= 1
    assert result['manager']['transfer_cost'] == 4 * len(result['manager']['transfers'])
    assert result['next_state']['bank'] == state['bank']
    assert result['next_state']['free_transfers'] == 1


@pytest.mark.parametrize('gw', [19, 38])
def test_initial_expiry_week_uses_scoring_chip_without_transfer_hit(gw):
    f = forecast(gw)
    result = plan_squad(f)
    assert result['manager']['chip']['recommended'] == 'bench_boost'
    assert result['next_state']['chips_used'] == [dict(chip='bench_boost', gameweek=gw)]
    assert result['manager']['transfer_cost'] == 0
    assert result['manager']['transfers'] == []
    assert result['next_state']['free_transfers'] == 1
    assert result['squad']['predicted_points'] == pytest.approx(sum(p['predicted_points'] for p in result['squad']['squad']) + result['squad']['captain']['predicted_points'], abs=.001)
    assert plan_squad(f, result['next_state']) == result
