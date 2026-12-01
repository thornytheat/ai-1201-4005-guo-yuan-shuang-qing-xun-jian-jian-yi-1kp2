from dataclasses import dataclass
from ..domain import integer
from ..patrol_intervals.ranking_signals import operating_window


@dataclass(frozen=True)
class Option:
    team: str
    eta: int
    travel: int


@dataclass(frozen=True)
class SwitchCall:
    switch: bool
    team: str
    eta: int
    reason: str
    switch_after: int


def plot_deadline(record):
    """结霜前到场的硬截止：meta.patrol_by 优先，其次作业窗口右端，最后档案失效时刻。"""
    details = record.station_details
    if details.get('patrol_by') is not None:
        return integer(details['patrol_by'], 'patrol_by')
    _, closes = operating_window(record)
    return min(closes, record.until)


def arrival_options(teams, plot, now, exclude=()):
    found = []
    for team in teams:
        if team.key in exclude:
            continue
        travel = team.travel.get(plot)
        if travel is None:
            continue
        found.append(Option(team.key, now + travel, travel))
    found.sort(key=lambda option: (option.eta, option.team))
    return found


def choose_new_team(teams, plot, now, deadline):
    """新单派给最早到场的队伍；都赶不上结霜时仍派最早的一单并标记 on_time=False。"""
    options = arrival_options(teams, plot, now)
    if not options:
        return None
    feasible = [option for option in options if option.eta <= deadline]
    return feasible[0] if feasible else options[0]


def reassignment(incumbent, accept_by, teams, plot, now, deadline):
    """判断未接单的原队是否还值得等。

    原队的可等窗口在 accept_by 结束；但候补队最晚必须在 deadline-travel 前出发，
    否则等原队回话会让候补错过结霜前到场。两者取较早者作为改派时点。
    """
    options = arrival_options(teams, plot, now, exclude={incumbent})
    if not options:
        return SwitchCall(False, '', 0, 'no-alternate-team', accept_by)
    best = options[0]
    if best.eta > deadline:
        return SwitchCall(False, best.team, best.eta, 'alternate-misses-deadline', accept_by)
    switch_after = min(accept_by, deadline - best.travel)
    if now < switch_after:
        return SwitchCall(False, best.team, best.eta, 'awaiting-incumbent', switch_after)
    reason = 'incumbent-silent' if now >= accept_by else 'wait-would-strand-alternate'
    return SwitchCall(True, best.team, best.eta, reason, switch_after)
