"""按请求时刻读取履约依据，并应用已生效的撤回记录。

与观测特征同样遵守双时钟纪律：反馈/撤回的到达时刻（actions.happened）与
撤回的生效时刻（extra.effective_at）都不晚于裁决时刻 `at` 时，撤回才生效。
晚到但尚未生效的撤回不会改变更早的推荐；一旦生效，原反馈立即从证据集合剔除。
"""

import json
from collections import defaultdict

from .contracts import (
    FulfillmentFact,
    StationEvidence,
    WithdrawalRecord,
    fact_weight,
    is_fulfillment_kind,
    is_withdrawal_kind,
)


def _load_rows(journal, actor, subject, at, horizon, shared):
    # 履约链按业务主体长期保留：撤回可能晚于反馈很久到达，不能被在线特征的短窗口截断。
    # 时间纪律由裁决上界 happened<=at 与撤回 effective_at<=at 保证。
    if horizon is None:
        return journal.sql.execute(
            'SELECT action_id, request_id, item_id, kind, happened, extra FROM actions '
            'WHERE happened <= :ceiling '
            "AND (:common OR (principal=:principal AND json_extract(extra,'$.subject')=:subject)) "
            'ORDER BY happened ASC, action_id ASC',
            {'ceiling': at, 'common': 1 if shared else 0,
             'principal': actor, 'subject': subject}).fetchall()
    return journal.sql.execute(
        'SELECT action_id, request_id, item_id, kind, happened, extra FROM actions '
        'WHERE happened > :floor AND happened <= :ceiling '
        "AND (:common OR (principal=:principal AND json_extract(extra,'$.subject')=:subject)) "
        'ORDER BY happened ASC, action_id ASC',
        {'floor': max(0, at - horizon), 'ceiling': at, 'common': 1 if shared else 0,
         'principal': actor, 'subject': subject}).fetchall()


def collect_view(journal, actor, subject, at, settings):
    horizon = settings.get('fulfillment_horizon', None)
    if horizon is not None:
        horizon = int(horizon)
    shared = bool(settings.get('shared_history', False))
    rows = _load_rows(journal, actor, subject, at, horizon, shared)

    facts = []
    withdrawals = []
    for row in rows:
        try:
            extra = json.loads(row['extra'] or '{}')
        except (ValueError, TypeError):
            extra = {}
        if not isinstance(extra, dict):
            extra = {}
        kind = row['kind'] or ''
        if is_withdrawal_kind(kind, settings):
            withdrawals.append(WithdrawalRecord(
                action_id=row['action_id'],
                target_action_id=extra.get('target_action_id') or '',
                station_ref=row['item_id'] or extra.get('station_ref') or '',
                request_id=row['request_id'] or '',
                happened=int(row['happened']),
                effective_at=int(extra.get('effective_at', row['happened'])),
                reason=extra.get('reason')))
        elif is_fulfillment_kind(kind, settings):
            facts.append(FulfillmentFact(
                action_id=row['action_id'], kind=kind,
                station_ref=row['item_id'] or extra.get('station_ref') or '',
                request_id=row['request_id'] or '', happened=int(row['happened']),
                weight=fact_weight(extra), outcome=extra.get('outcome'),
                note=extra.get('note')))

    # 裁决时刻已经到达且已经生效的撤回。SQL 的 happened<=at 保证“已到达”。
    effective = [record for record in withdrawals if record.effective_at <= at]
    targeted = {record.target_action_id for record in effective if record.target_action_id}

    # 不带目标的站点级撤回：撤回该站最后一条履约反馈（按发生时刻与标识稳定取末条）。
    station_retractions = {}
    for record in effective:
        if record.target_action_id or not record.station_ref:
            continue
        incumbent = station_retractions.get(record.station_ref)
        if incumbent is None or (record.effective_at, record.action_id) > (incumbent.effective_at, incumbent.action_id):
            station_retractions[record.station_ref] = record

    by_station = defaultdict(list)
    for fact in facts:
        if fact.station_ref:
            by_station[fact.station_ref].append(fact)

    station_refs = set(by_station)
    station_refs.update(record.station_ref for record in effective if record.station_ref)
    station_refs.update(fact.station_ref for fact in facts if fact.station_ref)

    evidences = {}
    for ref in sorted(station_refs):
        station_facts = sorted(by_station.get(ref, ()), key=lambda fact: (fact.happened, fact.action_id))
        latest_id = station_facts[-1].action_id if station_facts else None
        retraction = station_retractions.get(ref)
        active, voided = [], []
        for fact in station_facts:
            withdrawn = fact.action_id in targeted
            if retraction is not None and fact.action_id == latest_id:
                withdrawn = True
            (voided if withdrawn else active).append(fact)
        related_withdrawals = [
            record for record in effective
            if record.station_ref == ref
            or (record.target_action_id and any(fact.action_id == record.target_action_id for fact in station_facts))
        ]
        related_withdrawals.sort(key=lambda record: (record.effective_at, record.action_id))
        if active:
            state = 'backed'
        elif voided or related_withdrawals:
            state = 'evidence_withdrawn'
        else:
            state = 'unobserved'
        evidences[ref] = StationEvidence(
            station_ref=ref, state=state,
            trust=round(sum(fact.weight for fact in active), 6),
            last_at=max((fact.happened for fact in active), default=None),
            active=tuple(active), voided=tuple(voided),
            withdrawals=tuple(related_withdrawals))

    ordered_withdrawals = tuple(sorted(effective, key=lambda record: (record.effective_at, record.action_id)))
    from .contracts import FulfillmentView

    return FulfillmentView(at=at, subject=subject, actor=actor, horizon=horizon,
                          stations=evidences, withdrawals=ordered_withdrawals,
                          event_count=len(facts) + len(withdrawals))
