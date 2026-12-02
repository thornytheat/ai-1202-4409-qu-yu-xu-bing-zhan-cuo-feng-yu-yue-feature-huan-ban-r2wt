from dataclasses import asdict, dataclass

from ..storage import Problem, key, number, whole


# 实际履约反馈的动作类别。参考既有 `acknowledge` 的动词过去式命名，
# 规范类别为 `fulfilled`；其余别名用于兼容来源端的不同叫法。
DEFAULT_FULFILLMENT_KINDS = (
    'fulfilled', 'completed', 'completion', 'performance', 'delivered',
)
# 撤回记录本身也是一条幂等动作，以 withdrawal 自己的 action_id 去重。
DEFAULT_WITHDRAWAL_KINDS = (
    'withdraw', 'withdrawal', 'retract', 'retracted', 'revoke', 'revoked',
)


def normalize_kind(kind):
    return str(kind or '').strip().lower().replace('-', '_').replace(' ', '_')


def _configured(kinds, settings, default):
    supplied = (settings or {}).get(kinds) if settings else None
    if not supplied:
        return tuple(default)
    return tuple(normalize_kind(item) for item in supplied)


def is_fulfillment_kind(kind, settings=None):
    normalized = normalize_kind(kind)
    if not normalized:
        return False
    if normalized in _configured('fulfillment_kinds', settings, DEFAULT_FULFILLMENT_KINDS):
        return True
    return normalized.startswith(('fulfil', 'fulfill')) or normalized in {'complete', 'done'}


def is_withdrawal_kind(kind, settings=None):
    normalized = normalize_kind(kind)
    if not normalized:
        return False
    if normalized in _configured('withdrawal_kinds', settings, DEFAULT_WITHDRAWAL_KINDS):
        return True
    return normalized.endswith('_withdraw') or normalized.startswith('withdraw_') or 'withdrawal' in normalized


def fact_weight(extra):
    """一条履约反馈的证据权重；缺省视为 1 次有效履约。"""
    if not isinstance(extra, dict):
        return 1.0
    for field in ('score', 'weight', 'trust'):
        value = extra.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return round(min(1.0, max(0.0, float(value))), 6)
    rating = extra.get('rating')
    if isinstance(rating, (int, float)) and not isinstance(rating, bool):
        return round(min(1.0, max(0.0, float(rating) / 5.0)), 6)
    return 1.0


def feedback_extra(raw, kind):
    """从履约反馈原文中抽取可沉淀的履约依据字段；非履约类反馈返回空。"""
    if not is_fulfillment_kind(kind):
        return {}
    meta = {}
    outcome = raw.get('outcome') if isinstance(raw, dict) else None
    if outcome is None and isinstance(raw, dict):
        outcome = raw.get('result')
    if outcome is not None:
        meta['outcome'] = key(outcome, 'outcome', 40)
    weight = None
    for field in ('score', 'weight', 'trust'):
        if isinstance(raw, dict) and raw.get(field) is not None:
            weight = number(raw[field], field, 0.0, 1.0)
            break
    if weight is None and isinstance(raw, dict) and raw.get('rating') is not None:
        weight = round(number(raw['rating'], 'rating', 0.0, 5.0) / 5.0, 6)
    if weight is not None:
        meta['weight'] = round(weight, 6)
    if isinstance(raw, dict) and raw.get('delivered_kw') is not None:
        meta['delivered_kw'] = number(raw['delivered_kw'], 'delivered_kw', 0.0, 1e9)
    shift = None
    if isinstance(raw, dict):
        shift = raw.get('shift_id') or raw.get('shift') or raw.get('slot')
    if shift is not None:
        meta['shift'] = key(shift, 'shift', 80)
    return meta


@dataclass(frozen=True)
class FulfillmentFact:
    action_id: str
    kind: str
    station_ref: str
    request_id: str
    happened: int
    weight: float
    outcome: str | None
    note: str | None

    def describe(self):
        return {'action_id': self.action_id, 'kind': self.kind, 'identifier': self.station_ref,
                'request_id': self.request_id, 'recorded_at': self.happened,
                'weight': self.weight, 'outcome': self.outcome, 'note': self.note}


@dataclass(frozen=True)
class WithdrawalRecord:
    action_id: str
    target_action_id: str
    station_ref: str
    request_id: str
    happened: int
    effective_at: int
    reason: str | None

    def describe(self):
        return asdict(self)


@dataclass(frozen=True)
class StationEvidence:
    station_ref: str
    state: str  # backed | evidence_withdrawn | unobserved
    trust: float
    last_at: int | None
    active: tuple[FulfillmentFact, ...]
    voided: tuple[FulfillmentFact, ...]
    withdrawals: tuple[WithdrawalRecord, ...]

    def basis(self):
        return {'identifier': self.station_ref, 'basis_state': self.state, 'trust': self.trust,
                'last_fulfilled_at': self.last_at,
                'active_action_ids': [fact.action_id for fact in self.active],
                'withdrawn_action_ids': [fact.action_id for fact in self.voided],
                'withdrawal_ids': [record.action_id for record in self.withdrawals]}


@dataclass(frozen=True)
class FulfillmentView:
    at: int
    subject: str
    actor: str
    horizon: int | None
    stations: dict
    withdrawals: tuple[WithdrawalRecord, ...]
    event_count: int

    @property
    def has_history(self):
        return self.event_count > 0

    def describe(self):
        return {'as_of': self.at, 'subject': self.subject, 'actor': self.actor,
                'horizon': self.horizon, 'event_count': self.event_count,
                'stations': {ref: evidence.basis() for ref, evidence in sorted(self.stations.items())},
                'withdrawals': [record.describe() for record in self.withdrawals]}


@dataclass(frozen=True)
class WithdrawalRequest:
    withdrawal_id: str
    target_action_id: str
    request_id: str
    subject: str
    item_id: str
    effective_at: int | None
    reason: str | None
    note: str | None
    kind: str

    @classmethod
    def read(cls, raw, now):
        if not isinstance(raw, dict):
            raise Problem('object_required', 'withdrawal must be an object')
        identifier = raw.get('action_id') or raw.get('withdraw_id') or raw.get('withdrawal_id') or raw.get('id')
        withdrawal_id = key(identifier, 'action_id')
        target = (raw.get('target_action_id') or raw.get('feedback_action_id')
                  or raw.get('original_action_id') or raw.get('ref_action_id')
                  or raw.get('target_id') or raw.get('feedback_id') or raw.get('target') or '')
        target_action_id = key(target, 'target_action_id') if target else ''
        request_id = key(raw['request_id'], 'request_id') if raw.get('request_id') else ''
        subject = key(raw['subject'], 'subject') if raw.get('subject') else ''
        item_id = key(raw['item_id'], 'item_id') if raw.get('item_id') else ''
        if not target_action_id and not item_id:
            raise Problem('withdrawal_target_required', 'withdrawal needs target_action_id or item_id')
        effective_raw = raw.get('effective_at', raw.get('effective_time', raw.get('at')))
        effective_at = whole(effective_raw, 'effective_at') if effective_raw is not None else None
        reason = key(raw['reason'], 'reason', 200) if raw.get('reason') else None
        note = key(raw['note'], 'note', 400) if raw.get('note') else None
        kind = normalize_kind(raw.get('kind') or 'withdraw')
        if not is_withdrawal_kind(kind):
            kind = 'withdraw'
        return cls(withdrawal_id, target_action_id, request_id, subject, item_id,
                   effective_at, reason, note, kind)

    @property
    def resolved_effective_at(self):
        return self.effective_at if self.effective_at is not None else None
