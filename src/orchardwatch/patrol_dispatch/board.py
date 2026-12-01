from contextlib import contextmanager
from pathlib import Path
from sqlite3 import IntegrityError, Row, connect
import json

from ..domain import InputError, RevisionConflict, canonical, fingerprint
from .contracts import parse_acceptance, parse_ask
from .service import choose_new_team, plot_deadline, reassignment

ORDER_COLUMNS = ('order_id', 'plot', 'team', 'status', 'request_id', 'issued_at', 'accept_by',
                 'arrival_eta', 'deadline', 'accepted_at', 'replaces')
SELECT_ORDER = f"SELECT {','.join(ORDER_COLUMNS)} FROM shed_orders"


class _BoardRace(Exception):
    """A concurrent writer moved the board between our reads and writes."""


class DispatchBoard:
    """巡棚单看板：与巡检档案共用同一个 SQLite 文件，独立表结构。

    三条硬约束都由数据库兜底：
    - shed_orders 上的部分唯一索引保证同一地块只有一张有效单（issued/accepted）；
    - dispatch_requests 以 request_id 为主键保存首次响应，重试原样返回；
    - 接单只通过条件 UPDATE 前进状态，已被替换的单不会被迟到接单恢复。
    """

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS shed_orders (
                    order_id TEXT PRIMARY KEY,
                    plot TEXT NOT NULL,
                    team TEXT NOT NULL,
                    status TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    issued_at INTEGER NOT NULL,
                    accept_by INTEGER NOT NULL,
                    arrival_eta INTEGER NOT NULL,
                    deadline INTEGER NOT NULL,
                    accepted_at INTEGER,
                    replaces TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_order_per_plot
                    ON shed_orders(plot) WHERE status IN ('issued','accepted');
                CREATE TABLE IF NOT EXISTS dispatch_requests (
                    request_id TEXT PRIMARY KEY,
                    ask_digest TEXT NOT NULL,
                    response TEXT NOT NULL,
                    created_at INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS acceptance_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT NOT NULL,
                    team TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    at INTEGER NOT NULL,
                    result TEXT NOT NULL);
            ''')

    @contextmanager
    def connect(self):
        db = connect(self.path, timeout=8)
        db.row_factory = Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _active(db, plot):
        return db.execute(SELECT_ORDER + " WHERE plot=? AND status IN ('issued','accepted')",
                          (plot,)).fetchone()

    @staticmethod
    def _order(db, order_id):
        return db.execute(SELECT_ORDER + ' WHERE order_id=?', (order_id,)).fetchone()

    @staticmethod
    def _insert(db, ask, plot, team, eta, now, deadline, replaces):
        if replaces is None:
            order_id = fingerprint(['shed-order', plot, 'root', ask.request_id])
        else:
            order_id = fingerprint(['shed-order', plot, replaces, team])
        db.execute('INSERT INTO shed_orders VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (order_id, plot, team, 'issued', ask.request_id, now,
                    now + ask.accept_timeout, eta, deadline, None, replaces))
        return DispatchBoard._order(db, order_id)

    @staticmethod
    def _supersede(db, order):
        changed = db.execute("UPDATE shed_orders SET status='superseded' WHERE order_id=? AND status='issued'",
                             (order['order_id'],)).rowcount
        if not changed:
            raise _BoardRace('order left issued state during reassignment')

    @staticmethod
    def _view(row, decision, reason, rank, risk, call=None):
        view = {'order_id': row['order_id'], 'plot': row['plot'], 'team': row['team'],
                'status': row['status'], 'decision': decision, 'reason': reason,
                'issued_at': row['issued_at'], 'accept_by': row['accept_by'],
                'arrival_eta': row['arrival_eta'], 'deadline': row['deadline'],
                'on_time': row['arrival_eta'] <= row['deadline'],
                'accepted_at': row['accepted_at'], 'replaces': row['replaces'],
                'rank': rank, 'risk': risk}
        if call is not None:
            view['switch_after'] = call.switch_after
            view['alternate_team'] = call.team or None
        return view

    def _place(self, db, ask, hit, rank, now):
        record = hit.record
        risk = hit.readings_basis.get('calibrated_probability')
        if isinstance(risk, float):
            risk = round(risk, 6)
        deadline = plot_deadline(record)
        active = self._active(db, record.key)
        if active is not None and active['status'] == 'accepted':
            return self._view(active, 'kept-incumbent', 'incumbent-accepted', rank, risk), None
        if active is None:
            pick = choose_new_team(ask.teams, record.key, now, deadline)
            if pick is None:
                return None, {'plot': record.key, 'reason': 'no-team-coverage'}
            row = self._insert(db, ask, record.key, pick.team, pick.eta, now, deadline, None)
            advice = reassignment(row['team'], row['accept_by'], ask.teams, record.key, now, deadline)
            return self._view(row, 'issued-new', 'assigned-earliest-arrival', rank, risk, advice), None
        call = reassignment(active['team'], active['accept_by'], ask.teams, record.key, now, deadline)
        if not call.switch:
            return self._view(active, 'kept-incumbent', call.reason, rank, risk, call), None
        self._supersede(db, active)
        row = self._insert(db, ask, record.key, call.team, call.eta, now, deadline, active['order_id'])
        advice = reassignment(row['team'], row['accept_by'], ask.teams, record.key, now, deadline)
        return self._view(row, 'reassigned', call.reason, rank, risk, advice), None

    def _dispatch_once(self, ask, digest, selection, revision, now):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            stored = db.execute('SELECT ask_digest,response FROM dispatch_requests WHERE request_id=?',
                                (ask.request_id,)).fetchone()
            if stored is not None:
                if stored['ask_digest'] != digest:
                    raise InputError('request_id already used with a different payload')
                return json.loads(stored['response'])
            orders, unassigned = [], []
            for rank, hit in enumerate(selection.nominated_zones, 1):
                try:
                    view, gap = self._place(db, ask, hit, rank, now)
                except InputError:
                    view, gap = None, {'plot': hit.record.key, 'reason': 'invalid-deadline'}
                if view is not None:
                    orders.append(view)
                if gap is not None:
                    unassigned.append(gap)
            if orders and not unassigned:
                status = 'orders-issued'
            elif orders:
                status = 'orders-partial'
            else:
                status = 'manual-review'
            response = {'status': status, 'request_id': ask.request_id, 'at': now,
                        'cursor': revision.cursor, 'generation': revision.generation,
                        'accept_timeout': ask.accept_timeout, 'selection_cause': selection.cause,
                        'orders': orders, 'unassigned': unassigned}
            db.execute('INSERT INTO dispatch_requests VALUES (?,?,?,?)',
                       (ask.request_id, digest, canonical(response), now))
            return response

    def dispatch_plan(self, request, principal, selection, revision, now):
        ask = parse_ask(request.get('dispatch', {}))
        digest = fingerprint([principal.key, canonical(request)])
        for _ in range(4):
            try:
                return self._dispatch_once(ask, digest, selection, revision, now)
            except (IntegrityError, _BoardRace):
                continue
        raise RevisionConflict('dispatch board is busy')

    def accept(self, packet, principal, now):
        order_id, team, at = parse_acceptance(packet, now)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._order(db, order_id)
            if row is None:
                raise InputError('unknown order')
            if row['team'] != team:
                raise InputError('order is assigned to another team')
            if row['status'] == 'issued':
                changed = db.execute(
                    "UPDATE shed_orders SET status='accepted',accepted_at=? WHERE order_id=? AND status='issued'",
                    (at, order_id)).rowcount
                result = 'accepted' if changed else 'late-superseded'
            elif row['status'] == 'accepted':
                result = 'already-accepted'
            else:
                result = 'late-superseded'
            db.execute('INSERT INTO acceptance_events (order_id,team,actor,at,result) VALUES (?,?,?,?,?)',
                       (order_id, team, principal.key, at, result))
            refreshed = self._order(db, order_id)
            current = self._active(db, row['plot'])
            return {'order_id': order_id, 'plot': row['plot'], 'team': team, 'result': result, 'at': at,
                    'order': _public(refreshed), 'current_order': _public(current) if current else None}

    def active_orders(self):
        with self.connect() as db:
            found = db.execute(SELECT_ORDER + " WHERE status IN ('issued','accepted') ORDER BY deadline,plot").fetchall()
        return {'orders': [_public(row) for row in found], 'count': len(found)}


def _public(row):
    return {key: row[key] for key in ORDER_COLUMNS}
