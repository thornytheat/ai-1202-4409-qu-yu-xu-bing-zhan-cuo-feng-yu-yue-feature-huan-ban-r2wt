"""履约反馈证据的读取与撤回记录的幂等签发。"""

import json
import sqlite3
from dataclasses import asdict

from ..storage import Problem, fingerprint
from .contracts import WithdrawalRequest, is_withdrawal_kind
from .history import collect_view


class FulfillmentService:
    def __init__(self, settings):
        self.settings = settings

    def collect(self, journal, actor, subject, at):
        return collect_view(journal, actor, subject, at, self.settings)

    def withdraw(self, journal, actor, raw, now):
        request = WithdrawalRequest.read(raw, now)
        signature = fingerprint(asdict(request))
        previous = journal.action(actor, request.withdrawal_id)
        if previous is not None:
            return self._duplicate(journal, actor, request, previous, signature)

        target_row = None
        if request.target_action_id:
            target_row = journal.sql.execute(
                'SELECT * FROM actions WHERE principal=? AND action_id=?',
                (actor, request.target_action_id)).fetchone()
            if target_row is None:
                raise Problem('withdrawal_target_missing', request.target_action_id, 404)
            if is_withdrawal_kind(target_row['kind'], self.settings):
                raise Problem('invalid_withdrawal_target', 'a withdrawal cannot target another withdrawal', 422)

        station = request.item_id or (target_row['item_id'] if target_row is not None else '')
        request_id = request.request_id or (target_row['request_id'] if target_row is not None else '')
        subject = request.subject
        if not subject and target_row is not None:
            try:
                subject = json.loads(target_row['extra'] or '{}').get('subject') or ''
            except (ValueError, TypeError):
                subject = ''
        if not subject and request_id:
            # 撤回报文通常带原回执编号：从已签发回执恢复业务主体，保证撤回与反馈同域。
            stored_receipt = journal.receipt(actor, request_id)
            if stored_receipt is not None:
                subject = stored_receipt[1].get('subject') or ''
        effective_at = request.effective_at if request.effective_at is not None else now
        extra = {
            'signature': signature,
            'kind': 'withdraw',
            'target_action_id': request.target_action_id,
            'effective_at': effective_at,
            'reason': request.reason,
            'note': request.note,
            'subject': subject,
            'station_ref': station,
        }
        try:
            journal.save_action(actor, request.withdrawal_id, request_id or '', station or '',
                                'withdraw', now, extra)
        except sqlite3.IntegrityError:
            # 并发同笔撤回：写锁串行化后这里只会在极端竞态下命中主键，
            # 重新读取并按同一签名返回一致结果。
            racing = journal.action(actor, request.withdrawal_id)
            if racing is None:
                raise
            return self._duplicate(journal, actor, request, racing, signature)
        stored = journal.action(actor, request.withdrawal_id)
        return self._response(stored, extra, duplicate=False)

    def _duplicate(self, journal, actor, request, previous, signature):
        extra = json.loads(previous['extra'] or '{}')
        if extra.get('signature') != signature:
            raise Problem('action_conflict', request.withdrawal_id, 409)
        return self._response(previous, extra, duplicate=True)

    @staticmethod
    def _response(row, extra, duplicate):
        return {
            'action_id': row['action_id'],
            'withdraw_id': row['action_id'],
            'withdrawal_id': row['action_id'],
            'kind': 'withdraw',
            'status': 'withdrawn',
            'duplicate': duplicate,
            'target_action_id': extra.get('target_action_id') or '',
            'item_id': row['item_id'] or extra.get('station_ref') or '',
            'request_id': row['request_id'] or '',
            'effective_at': extra.get('effective_at', row['happened']),
            'reason': extra.get('reason'),
            'recorded_at': row['happened'],
        }
