from dataclasses import dataclass
from ..domain import InputError, integer, object_value, rows, wording

# 巡棚单生命周期：issued 等待接单 → accepted 原队确认；改派把旧单置为 superseded 并签发新单。


@dataclass(frozen=True)
class Team:
    key: str
    travel: dict  # plot -> seconds


@dataclass(frozen=True)
class DispatchAsk:
    request_id: str
    accept_timeout: int
    teams: tuple


def parse_ask(raw):
    block = object_value(raw, 'dispatch request')
    request_id = wording(block.get('request_id', ''), 'request_id', 120)
    if not request_id:
        raise InputError('dispatch request_id required')
    accept_timeout = integer(block.get('accept_timeout', 300), 'accept_timeout', 0, 86400)
    teams = []
    for entry in rows(block.get('teams', []), 'teams', 32):
        card = object_value(entry, 'team')
        key = wording(card.get('id', ''), 'team id', 80)
        if not key:
            raise InputError('team id required')
        legs = object_value(card.get('travel', {}), 'team travel')
        if len(legs) > 200:
            raise InputError('team travel: too many plots')
        travel = {}
        for plot, seconds in legs.items():
            travel[wording(plot, 'travel plot', 80)] = integer(seconds, 'travel seconds', 0, 86400)
        teams.append(Team(key, travel))
    if not teams:
        raise InputError('dispatch requires at least one team')
    keys = [team.key for team in teams]
    if len(set(keys)) != len(keys):
        raise InputError('duplicate team id')
    return DispatchAsk(request_id, accept_timeout, tuple(teams))


def parse_acceptance(raw, now):
    packet = object_value(raw, 'acceptance')
    order_id = wording(packet.get('order_id', ''), 'order_id', 120)
    team = wording(packet.get('team', ''), 'team', 80)
    if not order_id or not team:
        raise InputError('acceptance requires order_id and team')
    return order_id, team, integer(packet.get('at', now), 'at')
