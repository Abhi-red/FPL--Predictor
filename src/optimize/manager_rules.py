"""Pure FPL bookkeeping; every cash amount is an integer tenth of a million."""
import math
from collections import Counter

POSITIONS = {'GK': 2, 'DEF': 5, 'MID': 5, 'FWD': 3}
CHIPS = ('wildcard', 'free_hit', 'bench_boost', 'triple_captain')


def integer(value, name, low=0, high=None):
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        raise ValueError(f'{name} must be an integer in range {low}..{high}')
    return value


def finite(value, name, low=0, high=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < low or (high is not None and value > high):
        raise ValueError(f'{name} must be finite and in range {low}..{high}')
    return float(value)


def selling_price(purchase, current):
    integer(purchase, 'purchase price', 1)
    integer(current, 'current price', 1)
    return current if current <= purchase else purchase + (current - purchase) // 2


def transfer_accounting(free_transfers, count, chip=None):
    integer(free_transfers, 'free transfers', 0, 5)
    integer(count, 'transfer count', 0, 15)
    if chip in ('wildcard', 'free_hit'):
        return 0, min(5, free_transfers + 1)
    return 4 * max(0, count - free_transfers), min(5, max(0, free_transfers - count) + 1)


def available_chips(gameweek, used):
    window = (gameweek - 1) // 19
    taken = {r['chip'] for r in used if (r['gameweek'] - 1) // 19 == window}
    if any(r['chip'] == 'free_hit' and r['gameweek'] == gameweek - 1 for r in used):
        taken.add('free_hit')
    return [c for c in CHIPS if c not in taken]


def legal_squad(ids, players):
    return (len(ids) == 15 and len(set(ids)) == 15
            and Counter(players[i]['position'] for i in ids) == POSITIONS
            and max(Counter(players[i]['team'] for i in ids).values()) <= 3)


def validate_forecast(forecast):
    if not isinstance(forecast, dict) or not isinstance(forecast.get('season'), str) or not forecast['season']:
        raise ValueError('forecast requires a season')
    gw = integer(forecast.get('gameweek'), 'gameweek', 1, 38)
    weeks = forecast.get('horizon_gameweeks')
    if not isinstance(weeks, list) or not weeks or len(weeks) > 6 or weeks != list(range(gw, gw + len(weeks))) or weeks[-1] > 38:
        raise ValueError('horizon must contain one to six consecutive gameweeks from the decision week')
    players = {}
    if not isinstance(forecast.get('players'), list):
        raise ValueError('forecast requires players')
    for p in forecast['players']:
        if not isinstance(p, dict): raise ValueError('invalid player')
        i = integer(p.get('player_id'), 'player id', 1)
        if i in players: raise ValueError('duplicate player id')
        if p.get('position') not in POSITIONS or not isinstance(p.get('web_name'), str):
            raise ValueError('invalid position/name')
        if not isinstance(p.get('team'), (str, int)) or isinstance(p.get('team'), bool):
            raise ValueError('invalid club')
        integer(p.get('price'), 'price', 1, 1000)
        if not isinstance(p.get('projections'), list): raise ValueError('missing projections')
        projections = {}
        for row in p['projections']:
            if not isinstance(row, dict): raise ValueError('invalid projection')
            week = integer(row.get('gameweek'), 'projection gameweek', 1, 38)
            if week in projections or week not in weeks: raise ValueError('duplicate or out-of-horizon projection')
            finite(row.get('expected_points'), 'expected points', low=-100)
            finite(row.get('play_probability'), 'play probability', 0, 1)
            finite(row.get('expected_minutes'), 'expected minutes', 0, 270)
            if 'fixture_count' in row: integer(row['fixture_count'], 'fixture count', 0, 3)
            if row['play_probability'] == 0 and abs(row['expected_points']) > 1e-9:
                raise ValueError('nonzero expectation with zero appearance probability')
            projections[week] = dict(row)
        if set(projections) != set(weeks): raise ValueError('player needs every horizon week')
        players[i] = dict(p, weeks=projections)
    if len(players) < 15: raise ValueError('need at least 15 players')
    return players, weeks


def validate_state(state, forecast, players):
    if not isinstance(state, dict) or state.get('schema_version') != 1:
        raise ValueError('unsupported manager state schema')
    if state.get('season') != forecast['season']:
        raise ValueError('manager state belongs to a different season; explicit reset required')
    last = integer(state.get('last_gameweek'), 'last gameweek', 1, 38)
    started = integer(state.get('started_gameweek'), 'started gameweek', 1, last)
    if last > forecast['gameweek']: raise ValueError('cannot rewind manager state')
    integer(state.get('bank'), 'bank', 0, 10000)
    integer(state.get('free_transfers'), 'free transfers', 0, 5)
    def check_roster(rows):
        if not isinstance(rows, list): raise ValueError('invalid state players')
        ids = []
        for r in rows:
            if not isinstance(r, dict): raise ValueError('invalid owned player')
            i = integer(r.get('player_id'), 'owned player id', 1)
            if i not in players: raise ValueError(f'owned player {i} absent from forecast')
            integer(r.get('purchase_price'), 'purchase price', 1, 1000)
            ids.append(i)
        # Real club transfers can temporarily put four owned players at one
        # club. Validate ownership structure here; the next decision repairs
        # the current club cap through the selection constraints.
        if len(ids) != 15 or len(set(ids)) != 15 or Counter(players[i]['position'] for i in ids) != POSITIONS:
            raise ValueError('state does not contain a valid squad structure')
    check_roster(state.get('players'))
    used = state.get('chips_used')
    if not isinstance(used, list): raise ValueError('invalid chips ledger')
    seen, used_weeks = set(), set()
    for row in used:
        if not isinstance(row, dict) or row.get('chip') not in CHIPS: raise ValueError('invalid chip ledger')
        week = integer(row.get('gameweek'), 'chip gameweek', 1, last)
        key = (row['chip'], (week - 1) // 19)
        if key in seen or week in used_weeks: raise ValueError('duplicate chip/window or multiple chips in a week')
        if row['chip'] == 'free_hit' and any(r['chip'] == 'free_hit' and abs(r['gameweek'] - week) == 1 for r in used if r is not row):
            raise ValueError('consecutive free hits')
        seen.add(key); used_weeks.add(week)
    restore = state.get('free_hit_restore')
    if restore is not None:
        if not isinstance(restore, dict): raise ValueError('invalid free hit restore')
        check_roster(restore.get('players'))
        integer(restore.get('bank'), 'restored bank', 0, 10000)
        if not any(r['chip'] == 'free_hit' and r['gameweek'] == last for r in used):
            raise ValueError('restore without free hit')
    if last == forecast['gameweek'] and not isinstance(state.get('last_decision'), dict):
        raise ValueError('same-week state missing frozen decision')


def settle_roster(state, ids, players, chip=None):
    """Return permanent-cost roster, cash, and optional pre-FH restoration."""
    owned = {r['player_id']: r['purchase_price'] for r in state['players']} if state else {}
    old = set(owned)
    new = set(ids)
    bank = state['bank'] if state else 1000
    bank += sum(selling_price(owned[i], players[i]['price']) for i in old - new)
    bank -= sum(players[i]['price'] for i in new - old)
    rows = [dict(player_id=i, purchase_price=owned.get(i, players[i]['price']),
                 last_known_price=players[i]['price'], web_name=players[i]['web_name'],
                 position=players[i]['position'], team=players[i]['team']) for i in sorted(ids)]
    restore = dict(players=state['players'], bank=state['bank']) if chip == 'free_hit' and state else None
    if bank < 0: raise ValueError('decision exceeds available cash')
    return rows, bank, restore


def recover_departed_players(state, players, weeks):
    """Allow a departed owned player to be sold at an explicitly archived price.

    Archived prices are a conservative operational fallback, not a live quote.
    No identity or value is invented when neither ledger nor snapshot has it.
    """
    warnings = []
    if not isinstance(state, dict): return warnings
    snapshots = state.get('last_decision', {}).get('squad', {}).get('squad', []) if isinstance(state.get('last_decision'), dict) else []
    archived = {p.get('player_id'): p for p in snapshots if isinstance(p, dict)} if isinstance(snapshots, list) else {}
    rosters = [state.get('players', [])]
    if isinstance(state.get('free_hit_restore'), dict): rosters.append(state['free_hit_restore'].get('players', []))
    for roster in rosters:
        if not isinstance(roster, list): continue
        for owned in roster:
            if not isinstance(owned, dict): continue
            i = owned.get('player_id')
            if not isinstance(i, int) or i in players: continue
            metadata = owned if all(k in owned for k in ('position', 'team', 'web_name', 'last_known_price')) else archived.get(i)
            if not metadata: continue
            price = metadata.get('last_known_price')
            if price is None:
                old_price = finite(metadata.get('price'), 'archived million price', .1, 100)
                price = round(old_price * 10)
                if abs(old_price * 10 - price) > 1e-6: raise ValueError('invalid archived price precision')
            integer(price, 'archived price', 1, 1000)
            if metadata.get('position') not in POSITIONS or not isinstance(metadata.get('team'), (int, str)) or not isinstance(metadata.get('web_name'), str):
                raise ValueError('invalid archived player identity')
            players[i] = dict(player_id=i, web_name=metadata['web_name'], position=metadata['position'],
                              team=metadata['team'], price=price,
                              weeks={w: dict(gameweek=w, expected_points=0., play_probability=0., expected_minutes=0., fixture_count=0) for w in weeks})
            warnings.append(f"Owned player {i} absent from current feed: zero availability and archived last-known price {price / 10:.1f}m used for sale valuation. Verify live sale value when available.")
    return warnings
