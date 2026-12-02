"""M8 履约反馈驱动的复约首选、撤回生效与并发幂等回归。

覆盖任务叙述中的全部裁决约束：
- 实际履约反馈决定复约首选放冷班次；
- 晚到撤回生效后原反馈不再影响新推荐（双时钟）；
- 同一笔撤回并发重试结果一致（单条记录、单一效果）；
- 已签发回执固化当时的履约依据，后续撤回不改写历史；
- 首选站最后反馈被撤回时，按当班可用时段与履约依据联合裁决并在回执说明。
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import unittest

from icebank.desk import SupplyDesk
from icebank.fixtures import load_settings
from icebank.server import ROOT_ROUTE, Service
from icebank.storage import Problem


T0 = 1_000_000


def catalog_document():
    return {
        'draft': 'fulfillment-register',
        'expected_generation': 0,
        'changes': [
            {'operation': 'upsert', 'sequence': 1, 'identifier': 'valley-pick',
             'title': '蓄冰放冷夜谷首选站', 'detail': '夜谷窗口在裁决时刻仍可预约。',
             'source': '登记点V', 'district': '中区', 'category': '合同温层乙',
             'partner': 'compatible-primer', 'tags': ['蓄冰放冷', '区域供冷'],
             'audience': ['public'], 'opens': T0 - 100, 'closes': T0 + 100_000,
             'capacity': 5, 'demand_kw': 60.0, 'fallback': 80, 'quality': 0.9, 'flags': []},
            {'operation': 'upsert', 'sequence': 1, 'identifier': 'peak-record',
             'title': '蓄冰放冷高峰记录站', 'detail': '高峰班次留有实际履约记录。',
             'source': '登记点P', 'district': '北区', 'category': '合同温层甲',
             'partner': 'specialty-layer', 'tags': ['蓄冰放冷', '区域供冷'],
             'audience': ['public'], 'opens': T0 - 100, 'closes': T0 + 100_000,
             'capacity': 5, 'demand_kw': 60.0, 'fallback': 80, 'quality': 0.8, 'flags': ['peak']},
        ],
    }


@contextmanager
def running(desk):
    with Service(('127.0.0.1', 0), desk, 'terminal-operator', {'staff': 'staff-roster-demo'}) as service:
        thread = Thread(target=service.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield 'http://127.0.0.1:' + str(service.server_port)
        finally:
            service.shutdown()
            thread.join(timeout=2)


def ask(site, route, body=None, token=None):
    headers = {'Content-Type': 'application/json'}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    request = Request(site + route, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    try:
        with urlopen(request, timeout=5) as result:
            return result.status, json.load(result)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


class TestFulfillmentRepeatBooking(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'fulfillment.sqlite3'
        self.now = T0
        self.desk = SupplyDesk(self.path, load_settings(), lambda: self.now)
        self.desk.manage('stage', catalog_document())
        self.desk.manage('publish', {'draft': 'fulfillment-register', 'effective_at': T0 - 100})
        self.desk.manage('restrictions', {'expected_generation': 0, 'effective_at': T0 - 100, 'rules': []})

    def search(self, request_id, at, **extra):
        body = {'request_id': request_id, 'subject': 'ops-team', 'text': '蓄冰放冷',
                'at': at, 'amount': 1, 'demand_kw': 60.0, 'limit': 4}
        body.update(extra)
        return self.desk.search(body, 'reader')

    def fulfill(self, action_id, item, request_id='book-1', **extra):
        body = {'request_id': request_id, 'action_id': action_id, 'kind': 'fulfilled', 'item_id': item}
        body.update(extra)
        return self.desk.feedback('reader', body)

    def test_fulfilled_feedback_decides_repeat_preferred_shift(self):
        first = self.search('book-1', T0)
        self.assertEqual([line['identifier'] for line in first['cooling_schedule']],
                         ['valley-pick', 'peak-record'])
        self.fulfill('fb-valley-1', 'valley-pick', note='按时完成谷电放冷')
        self.fulfill('fb-peak-1', 'peak-record', score=0.9)

        self.now = T0 + 100
        repeat = self.search('book-2', T0 + 100, from_request='book-1')
        self.assertEqual(repeat['cooling_schedule'][0]['identifier'], 'valley-pick')
        view = repeat['details']['fulfillment']
        self.assertEqual(view['stations']['valley-pick']['basis_state'], 'backed')
        self.assertIn('fb-valley-1', view['stations']['valley-pick']['active_action_ids'])
        self.assertEqual(repeat['details']['fulfillment_adjudication']['decision_code'],
                         'fulfillment_backed_preferred_shift')
        primary_line = repeat['cooling_schedule'][0]
        self.assertEqual(primary_line['fulfillment']['basis_state'], 'backed')
        self.assertEqual(primary_line['fulfillment']['reason_code'],
                         'fulfillment_backed_preferred_shift')
        self.assertEqual(repeat['selection']['preferred_shift']['identifier'], 'valley-pick')
        self.assertIn('履约反馈', repeat['selection']['preferred_shift']['explanation'])

    def test_withdrawn_last_feedback_adjudicates_availability_and_keeps_receipt_basis(self):
        # 首选谷电站的履约反馈是复约依据；高峰站另有记录，构成题目中的两难。
        self.search('book-1', T0)
        self.fulfill('fb-valley-1', 'valley-pick')
        self.fulfill('fb-peak-1', 'peak-record')
        self.now = T0 + 100
        backed_receipt = self.search('book-2', T0 + 100, from_request='book-1')
        self.assertEqual(backed_receipt['details']['fulfillment']['stations']['valley-pick']['basis_state'], 'backed')

        # 晚到的撤回记录在 T0+200 生效，撤回首选站最后一条履约反馈。
        self.now = T0 + 200
        withdrawal = self.desk.withdraw('reader', {
            'action_id': 'wd-valley-1', 'kind': 'withdraw',
            'target_action_id': 'fb-valley-1', 'effective_at': T0 + 200,
            'reason': 'late_revocation'})
        self.assertFalse(withdrawal['duplicate'])
        self.assertEqual(withdrawal['target_action_id'], 'fb-valley-1')

        self.now = T0 + 300
        after = self.search('book-3', T0 + 300, from_request='book-2')
        states = {ref: evidence['basis_state'] for ref, evidence in after['details']['fulfillment']['stations'].items()}
        self.assertEqual(states['valley-pick'], 'evidence_withdrawn')
        self.assertEqual(states['peak-record'], 'backed')
        valley = after['details']['fulfillment']['stations']['valley-pick']
        self.assertEqual(valley['active_action_ids'], [])
        self.assertIn('fb-valley-1', valley['withdrawn_action_ids'])

        adjudication = after['details']['fulfillment_adjudication']
        # 不把未知当可靠：首选班次的依据状态必须是已撤回；
        # 也不纯按剩余记录改推高峰站而错过仍开放的谷电班次。
        self.assertEqual([line['identifier'] for line in after['cooling_schedule']][0], 'valley-pick')
        self.assertEqual(after['cooling_schedule'][0]['fulfillment']['basis_state'], 'evidence_withdrawn')
        self.assertEqual(adjudication['decision_code'],
                         'valley_shift_retained_after_evidence_withdrawal')
        self.assertEqual(adjudication['dilemma']['recorded_alternative'], 'peak-record')
        self.assertIn('撤回', adjudication['explanation'])
        self.assertIn('谷电', adjudication['explanation'])
        self.assertEqual(after['selection']['preferred_shift']['basis_state'], 'evidence_withdrawn')

        # R4：已签发的 book-2 回执仍能查到签发当时的履约依据快照。
        historical = self.desk.receipt('reader', 'book-2')
        historical_valley = historical['details']['fulfillment']['stations']['valley-pick']
        self.assertEqual(historical_valley['basis_state'], 'backed')
        self.assertEqual(historical_valley['active_action_ids'], ['fb-valley-1'])
        self.assertEqual(historical['selection']['preferred_shift']['decision_code'],
                         'fulfillment_backed_preferred_shift')

    def test_same_withdrawal_concurrent_retries_keep_one_consistent_result(self):
        self.search('book-1', T0)
        self.fulfill('fb-valley-1', 'valley-pick')
        self.now = T0 + 200
        body = {'action_id': 'wd-concurrent', 'kind': 'withdraw',
                'target_action_id': 'fb-valley-1', 'effective_at': T0 + 200}
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda _: self.desk.withdraw('reader', body), range(4)))
        self.assertTrue(all(reply['action_id'] == 'wd-concurrent' for reply in replies))
        self.assertEqual(sum(reply['duplicate'] for reply in replies), 3)
        self.assertEqual(sum(not reply['duplicate'] for reply in replies), 1)
        with self.desk.ledger.transaction() as tx:
            count = tx.sql.execute("SELECT COUNT(*) FROM actions WHERE action_id='wd-concurrent'").fetchone()[0]
        self.assertEqual(count, 1)

        self.now = T0 + 300
        after = self.search('book-repeat', T0 + 300)
        valley = after['details']['fulfillment']['stations']['valley-pick']
        self.assertEqual(valley['basis_state'], 'evidence_withdrawn')
        self.assertEqual(valley['active_action_ids'], [])

    def test_withdrawal_replay_conflicts_when_payload_changes(self):
        self.search('book-1', T0)
        self.fulfill('fb-valley-1', 'valley-pick')
        body = {'action_id': 'wd-idem', 'target_action_id': 'fb-valley-1', 'effective_at': T0 + 200}
        self.desk.withdraw('reader', body)
        self.assertTrue(self.desk.withdraw('reader', body)['duplicate'])
        with self.assertRaises(Problem) as raised:
            self.desk.withdraw('reader', dict(body, note='different reason'))
        self.assertEqual(raised.exception.code, 'action_conflict')
        self.assertEqual(raised.exception.status, 409)

    def test_future_effective_withdrawal_does_not_enter_early_decision(self):
        self.search('book-1', T0)
        self.fulfill('fb-valley-1', 'valley-pick')
        self.now = T0 + 200
        self.desk.withdraw('reader', {'action_id': 'wd-late', 'target_action_id': 'fb-valley-1',
                                      'effective_at': T0 + 1500})
        # 裁决时刻早于撤回生效时刻：原反馈仍然有效。
        self.now = T0 + 600
        early = self.search('book-early', T0 + 400)
        self.assertEqual(early['details']['fulfillment']['stations']['valley-pick']['basis_state'], 'backed')
        # 到达生效时刻后：撤回进入裁决。
        self.now = T0 + 1500
        late = self.search('book-late', T0 + 1500)
        self.assertEqual(late['details']['fulfillment']['stations']['valley-pick']['basis_state'],
                         'evidence_withdrawn')

    def test_station_level_withdrawal_works_through_feedback_endpoint(self):
        self.search('book-1', T0)
        self.fulfill('fb-valley-1', 'valley-pick')
        self.now = T0 + 100
        reply = self.desk.feedback('reader', {
            'request_id': 'book-1', 'action_id': 'wd-via-feedback',
            'kind': 'withdraw', 'item_id': 'valley-pick'})
        self.assertEqual(reply['action_id'], 'wd-via-feedback')
        self.assertFalse(reply['duplicate'])
        repeat = self.search('book-2', T0 + 100)
        self.assertEqual(repeat['details']['fulfillment']['stations']['valley-pick']['basis_state'],
                         'evidence_withdrawn')

    def test_withdrawal_requires_a_target(self):
        with self.assertRaises(Problem) as missing_target:
            self.desk.withdraw('reader', {'action_id': 'wd-missing', 'target_action_id': 'ghost-feedback'})
        self.assertEqual(missing_target.exception.code, 'withdrawal_target_missing')
        self.assertEqual(missing_target.exception.status, 404)
        with self.assertRaises(Problem) as no_target:
            self.desk.withdraw('reader', {'action_id': 'wd-empty'})
        self.assertEqual(no_target.exception.code, 'withdrawal_target_required')

    def test_plain_acknowledge_does_not_create_fulfillment_history(self):
        receipt = self.search('book-1', T0)
        target = receipt['cooling_schedule'][0]['identifier']
        self.desk.feedback('reader', {'request_id': 'book-1', 'action_id': 'ack-1',
                                      'item_id': target, 'kind': 'acknowledge'})
        self.now = T0 + 50
        repeat = self.search('book-2', T0 + 50)
        self.assertNotIn('fulfillment_adjudication', repeat['details'])
        self.assertTrue(all('fulfillment' not in line for line in repeat['cooling_schedule']))

    def test_http_withdrawal_route_is_idempotent_under_concurrency(self):
        self.search('book-1', T0)
        self.fulfill('fb-valley-1', 'valley-pick')
        self.now = T0 + 200
        with running(self.desk) as site:
            routes = ask(site, '/routes')[1]['routes']
            self.assertIn(f'POST {ROOT_ROUTE}/feedback/withdraw', routes)
            body = {'action_id': 'wd-http-conc', 'target_action_id': 'fb-valley-1',
                    'effective_at': T0 + 200}
            with ThreadPoolExecutor(max_workers=4) as pool:
                replies = list(pool.map(
                    lambda _: ask(site, ROOT_ROUTE + '/feedback/withdraw', body), range(4)))
            self.assertTrue(all(status == 200 for status, _ in replies), replies)
            self.assertEqual(sum(payload['duplicate'] for _, payload in replies), 3)
            # 同一笔撤回也可以经通用反馈入口提交，路由到同一处理。
            status, routed = ask(site, ROOT_ROUTE + '/feedback', {
                'request_id': 'book-1', 'action_id': 'wd-http-feedback',
                'kind': 'withdraw', 'item_id': 'peak-record'})
            self.assertEqual(status, 200, routed)
            self.assertEqual(routed['action_id'], 'wd-http-feedback')
        with self.desk.ledger.transaction() as tx:
            self.assertEqual(
                tx.sql.execute("SELECT COUNT(*) FROM actions WHERE action_id IN ('wd-http-conc','wd-http-feedback')").fetchone()[0], 2)


if __name__ == '__main__':
    unittest.main()
