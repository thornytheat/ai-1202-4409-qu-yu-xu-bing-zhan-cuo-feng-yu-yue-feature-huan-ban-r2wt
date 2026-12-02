"""履约反馈与撤回裁决（M8）。

实际履约反馈只来自已签发回执对应的当班站点；撤回记录带到达与生效两个时刻，
生效后的撤回会把原反馈移出后续推荐的履约依据。已签发回执在签发时固化证据快照，
之后的撤回不改写历史回执。
"""

from .contracts import (
    DEFAULT_FULFILLMENT_KINDS,
    DEFAULT_WITHDRAWAL_KINDS,
    FulfillmentFact,
    FulfillmentView,
    StationEvidence,
    WithdrawalRecord,
    WithdrawalRequest,
    feedback_extra,
    is_fulfillment_kind,
    is_withdrawal_kind,
    fact_weight,
)
from .history import collect_view
from .adjudication import adjudicate_order, shift_class
from .service import FulfillmentService

__all__ = [
    'DEFAULT_FULFILLMENT_KINDS',
    'DEFAULT_WITHDRAWAL_KINDS',
    'FulfillmentFact',
    'FulfillmentView',
    'StationEvidence',
    'WithdrawalRecord',
    'WithdrawalRequest',
    'feedback_extra',
    'is_fulfillment_kind',
    'is_withdrawal_kind',
    'fact_weight',
    'collect_view',
    'adjudicate_order',
    'shift_class',
    'FulfillmentService',
]
