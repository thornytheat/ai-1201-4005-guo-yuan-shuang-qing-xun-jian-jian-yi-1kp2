from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor

from orchardwatch.domain import InputError
from orchardwatch.engine import OrchardDesk
from orchardwatch.patrol_dispatch.contracts import Team
from orchardwatch.patrol_dispatch.service import choose_new_team, plot_deadline, reassignment
from tests.runtime_data import CaseData


class DispatchData(CaseData):
    def setUp(self):
        super().setUp()
        self.ask = deepcopy(self.demo['dispatch_request'])

    def dispatch_at(self, at, request_id, timeout=None, teams=None):
        request = deepcopy(self.ask)
        request['at'] = at
        request['dispatch']['request_id'] = request_id
        if timeout is not None:
            request['dispatch']['accept_timeout'] = timeout
        if teams is not None:
            request['dispatch']['teams'] = teams
        return self.desk.dispatch(request, self.actor)

    def order_for(self, response, plot):
        found = [entry for entry in response['orders'] if entry['plot'] == plot]
        self.assertEqual(len(found), 1)
        return found[0]


class TestDispatchIssue(DispatchData):
    def test_first_dispatch_follows_risk_order(self):
        result = self.dispatch_at(12000, 'req-1')
        self.assertEqual(result['status'], 'orders-issued')
        self.assertEqual([entry['plot'] for entry in result['orders']], ['plot-a5', 'plot-b9'])
        first = result['orders'][0]
        self.assertEqual(first['team'], 'team-riverside')
        self.assertEqual(first['status'], 'issued')
        self.assertEqual(first['decision'], 'issued-new')
        self.assertEqual(first['accept_by'], 12000 + 120)
        self.assertEqual(first['arrival_eta'], 12000 + 240)
        self.assertEqual(first['deadline'], 14500)
        self.assertTrue(first['on_time'])
        self.assertEqual(first['alternate_team'], 'team-ridge')
        self.assertEqual(result['unassigned'], [])

    def test_retry_returns_original_order_without_new_records(self):
        first = self.desk.dispatch(deepcopy(self.ask), self.actor)
        replay = self.desk.dispatch(deepcopy(self.ask), self.actor)
        self.assertEqual(replay, first)
        self.assertEqual(self.desk.current_orders()['count'], 2)

    def test_request_id_reuse_with_different_payload_is_rejected(self):
        first = self.dispatch_at(12000, 'req-1')
        changed = deepcopy(self.ask)
        changed['at'] = 12000
        changed['dispatch']['request_id'] = 'req-1'
        changed['dispatch']['accept_timeout'] = 999
        with self.assertRaisesRegex(InputError, 'different payload'):
            self.desk.dispatch(changed, self.actor)
        untouched = self.desk.dispatch(deepcopy(self.ask) | {'at': 12000, 'dispatch': dict(self.ask['dispatch'], request_id='req-1')}, self.actor)
        self.assertEqual(untouched, first)

    def test_dispatch_requires_request_id_and_teams(self):
        with self.assertRaisesRegex(InputError, 'request_id'):
            self.desk.dispatch({'text': 'frost orchard', 'dispatch': {'teams': []}}, self.actor)
        broken = deepcopy(self.ask)
        broken['dispatch']['teams'] = []
        with self.assertRaisesRegex(InputError, 'at least one team'):
            self.desk.dispatch(broken, self.actor)

    def test_empty_selection_needs_manual_review(self):
        request = deepcopy(self.ask)
        request['context'] = dict(request['context'], window=[20000, 20100])
        result = self.desk.dispatch(request, self.actor)
        self.assertEqual(result['status'], 'manual-review')
        self.assertEqual(result['orders'], [])
        self.assertEqual(result['selection_cause'], 'no-eligible-retrieval')

    def test_plot_without_team_coverage_is_unassigned(self):
        teams = [{'id': 'team-riverside', 'travel': {'plot-a5': 240}}]
        result = self.dispatch_at(12000, 'req-1', teams=teams)
        self.assertEqual(result['status'], 'orders-partial')
        self.assertEqual(result['unassigned'], [{'plot': 'plot-b9', 'reason': 'no-team-coverage'}])

    def test_dispatch_survives_service_restart(self):
        first = self.dispatch_at(12000, 'req-1')
        restart = OrchardDesk(self.path, self.desk.clock)
        followup = deepcopy(self.ask)
        followup['at'] = 12060
        followup['dispatch']['request_id'] = 'req-2'
        kept = restart.dispatch(followup, self.actor)
        self.assertEqual(self.order_for(kept, 'plot-a5')['order_id'],
                         self.order_for(first, 'plot-a5')['order_id'])


class TestReassignment(DispatchData):
    def test_incumbent_kept_while_accept_window_open(self):
        first = self.dispatch_at(12000, 'req-1')
        kept = self.dispatch_at(12060, 'req-2')
        order = self.order_for(kept, 'plot-a5')
        self.assertEqual(order['decision'], 'kept-incumbent')
        self.assertEqual(order['reason'], 'awaiting-incumbent')
        self.assertEqual(order['order_id'], self.order_for(first, 'plot-a5')['order_id'])
        self.assertEqual(order['switch_after'], 12120)
        self.assertEqual(self.desk.current_orders()['count'], 3)  # scheduled-replacement goes live at 12060

    def test_silent_incumbent_is_replaced_by_timely_alternate(self):
        first = self.dispatch_at(12000, 'req-1')
        original = self.order_for(first, 'plot-a5')
        moved = self.dispatch_at(12150, 'req-3')
        order = self.order_for(moved, 'plot-a5')
        self.assertEqual(order['decision'], 'reassigned')
        self.assertEqual(order['reason'], 'incumbent-silent')
        self.assertEqual(order['team'], 'team-ridge')
        self.assertEqual(order['replaces'], original['order_id'])
        self.assertEqual(order['accept_by'], 12150 + 120)
        active = self.desk.current_orders()['orders']
        self.assertEqual(len([row for row in active if row['plot'] == 'plot-a5']), 1)

    def test_switch_is_proactive_when_waiting_would_strand_alternate(self):
        self.dispatch_at(12000, 'req-1', timeout=900)
        early = self.dispatch_at(12479, 'req-2', timeout=900)
        self.assertEqual(self.order_for(early, 'plot-b9')['decision'], 'kept-incumbent')
        boundary = self.dispatch_at(12480, 'req-3', timeout=900)
        order = self.order_for(boundary, 'plot-b9')
        self.assertEqual(order['decision'], 'reassigned')
        self.assertEqual(order['reason'], 'wait-would-strand-alternate')
        self.assertEqual(order['team'], 'team-ridge')
        self.assertEqual(order['arrival_eta'], 12480 + 420)

    def test_no_switch_when_alternate_would_miss_frost(self):
        teams = [{'id': 'team-riverside', 'travel': {'plot-a5': 240, 'plot-b9': 300}},
                 {'id': 'team-ridge', 'travel': {'plot-a5': 420, 'plot-b9': 2000}}]
        self.dispatch_at(12000, 'req-1', teams=teams)
        kept = self.dispatch_at(12150, 'req-2', teams=teams)
        order = self.order_for(kept, 'plot-b9')
        self.assertEqual(order['decision'], 'kept-incumbent')
        self.assertEqual(order['reason'], 'alternate-misses-deadline')

    def test_accepted_order_is_never_reassigned(self):
        first = self.dispatch_at(12000, 'req-1')
        original = self.order_for(first, 'plot-a5')
        accepted = self.desk.accept_order(
            {'order_id': original['order_id'], 'team': original['team'], 'at': 12030}, self.actor)
        self.assertEqual(accepted['result'], 'accepted')
        kept = self.dispatch_at(12150, 'req-2')
        order = self.order_for(kept, 'plot-a5')
        self.assertEqual(order['decision'], 'kept-incumbent')
        self.assertEqual(order['reason'], 'incumbent-accepted')
        self.assertEqual(order['order_id'], original['order_id'])

    def test_concurrent_dispatch_leaves_one_active_order_per_plot(self):
        def submit(index):
            request = deepcopy(self.ask)
            request['dispatch']['request_id'] = f'conc-{index}'
            return self.desk.dispatch(request, self.actor)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(submit, range(8)))
        for plot in ('plot-a5', 'plot-b9'):
            identities = {tuple(entry['order_id'] for entry in result['orders'] if entry['plot'] == plot)
                          for result in results}
            self.assertEqual(len(identities), 1)
        self.assertEqual(self.desk.current_orders()['count'], 2)

    def test_concurrent_retry_of_one_request_replays_one_response(self):
        def submit(_):
            return self.desk.dispatch(deepcopy(self.ask), self.actor)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(submit, range(6)))
        self.assertTrue(all(result == results[0] for result in results))
        self.assertEqual(self.desk.current_orders()['count'], 2)

    def test_concurrent_reassignment_converges_on_one_replacement(self):
        self.dispatch_at(12000, 'req-1')
        def submit(index):
            request = deepcopy(self.ask)
            request['at'] = 12150
            request['dispatch']['request_id'] = f'race-{index}'
            return self.desk.dispatch(request, self.actor)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(submit, range(6)))
        active = [row for row in self.desk.current_orders()['orders'] if row['plot'] == 'plot-a5']
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]['team'], 'team-ridge')
        for result in results:
            self.assertEqual(self.order_for(result, 'plot-a5')['order_id'], active[0]['order_id'])


class TestAcceptance(DispatchData):
    def test_late_acceptance_never_revives_a_replaced_order(self):
        first = self.dispatch_at(12000, 'req-1')
        original = self.order_for(first, 'plot-a5')
        moved = self.dispatch_at(12150, 'req-2')
        current = self.order_for(moved, 'plot-a5')
        late = self.desk.accept_order(
            {'order_id': original['order_id'], 'team': original['team'], 'at': 12160}, self.actor)
        self.assertEqual(late['result'], 'late-superseded')
        self.assertEqual(late['order']['status'], 'superseded')
        self.assertEqual(late['current_order']['order_id'], current['order_id'])
        board = self.desk.current_orders()['orders']
        live = [row for row in board if row['plot'] == 'plot-a5']
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]['order_id'], current['order_id'])

    def test_accept_then_reaccept_is_idempotent(self):
        first = self.dispatch_at(12000, 'req-1')
        original = self.order_for(first, 'plot-a5')
        packet = {'order_id': original['order_id'], 'team': original['team'], 'at': 12010}
        self.assertEqual(self.desk.accept_order(packet, self.actor)['result'], 'accepted')
        again = self.desk.accept_order(packet, self.actor)
        self.assertEqual(again['result'], 'already-accepted')
        self.assertEqual(again['order']['accepted_at'], 12010)

    def test_acceptance_requires_known_order_and_assigned_team(self):
        first = self.dispatch_at(12000, 'req-1')
        original = self.order_for(first, 'plot-a5')
        with self.assertRaisesRegex(InputError, 'unknown order'):
            self.desk.accept_order({'order_id': 'missing', 'team': 'team-riverside'}, self.actor)
        with self.assertRaisesRegex(InputError, 'another team'):
            self.desk.accept_order({'order_id': original['order_id'], 'team': 'team-ridge'}, self.actor)


class TestSwitchRule(DispatchData):
    def test_deadline_prefers_explicit_patrol_by(self):
        record = self.choice.nominated_zones[0].record
        self.assertEqual(plot_deadline(record), 14500)
        overridden = type(record)(**{**record.__dict__,
                                     'station_details': dict(record.station_details, patrol_by=13000)})
        self.assertEqual(plot_deadline(overridden), 13000)

    def test_new_team_prefers_earliest_feasible_arrival(self):
        teams = (Team('slow', {'plot-a5': 99999}), Team('fast', {'plot-a5': 100}))
        pick = choose_new_team(teams, 'plot-a5', 1000, 14500)
        self.assertEqual(pick.team, 'fast')
        late = choose_new_team(teams, 'plot-a5', 1000, 1050)
        self.assertEqual(late.team, 'fast')  # 都迟到时仍派最早的一单
        self.assertGreater(late.eta, 1050)

    def test_switch_boundaries_are_exact(self):
        teams = (Team('incumbent', {'p': 10}), Team('relief', {'p': 100}))
        # accept_by 2000, deadline 1500 -> 候补最迟 1400 出发，改派时点取 1400
        self.assertFalse(reassignment('incumbent', 2000, teams, 'p', 1399, 1500).switch)
        call = reassignment('incumbent', 2000, teams, 'p', 1400, 1500)
        self.assertTrue(call.switch)
        self.assertEqual(call.reason, 'wait-would-strand-alternate')
        # 到达时刻恰好等于结霜截止仍算赶上
        self.assertTrue(reassignment('incumbent', 2000, teams, 'p', 1400, 1500).eta <= 1500)
        # 候补也赶不上时不再改派
        self.assertEqual(reassignment('incumbent', 2000, teams, 'p', 1401, 1500).reason,
                         'alternate-misses-deadline')
        # 无候补队伍时只能等原队
        solo = (Team('incumbent', {'p': 10}),)
        self.assertEqual(reassignment('incumbent', 2000, solo, 'p', 5000, 1500).reason,
                         'no-alternate-team')
