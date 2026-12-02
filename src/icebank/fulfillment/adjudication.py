"""当班可用时段与履约依据的联合裁决。

排序原则（确定性、可解释）：
1. 先看当班可用的班次类型：错峰业务优先谷电（无 ``peak`` 标记）时段，
   眼下仍开放的谷电班次是有时效的机会，不能被“只有高峰站有记录”的纯证据排序挤掉；
2. 同一班次类型内，有效履约依据的权重决定复约首选（信任度高者在前）；
   被生效撤回的反馈权重为 0，等同无依据，绝不把未知/已撤回当成可靠；
3. 仍无法区分时，沿用 M6 的能耗/裕量稳定键，再按检索名次与标识打破平局。
"""

VALLEY = 'valley'
PEAK = 'peak'

BACKED_CODE = 'fulfillment_backed_preferred_shift'
WITHDRAWN_HOLD_CODE = 'valley_shift_retained_after_evidence_withdrawal'
WITHDRAWN_HOLD_PEAK_CODE = 'available_shift_retained_after_evidence_withdrawal'
UNOBSERVED_CODE = 'availability_and_meter_based_shift'
BACKED_ALTERNATIVE_CODE = 'fulfillment_evidence_alternative'
VOIDED_ALTERNATIVE_CODE = 'withdrawn_evidence_not_used'
LEGACY_LINE_CODE = 'verified_surplus_window'


def shift_class(entry):
    return PEAK if 'peak' in tuple(getattr(entry, 'dispatch_flags', ())) else VALLEY


def shift_tier(entry):
    return 1 if shift_class(entry) == PEAK else 0


def _trust(evidence):
    return evidence.trust if evidence is not None and evidence.state == 'backed' else 0.0


def adjudication_key(candidate, view, requested):
    entry = candidate.entry
    evidence = view.stations.get(candidate.station_ref) if view is not None else None
    return (
        shift_tier(entry),
        -_trust(evidence),
        shift_tier(entry),  # 与 M6 energy_cost 首键一致，同档内保持原语义
        1 if candidate.feature.reason is not None else 0,
        round(candidate.feature.value - requested, 6),
        entry.service_ends,
        -candidate.match.relevance,
        candidate.station_ref,
    )


def _line_reason(candidate, evidence, rank):
    state = evidence.state if evidence is not None else 'unobserved'
    if rank == 0:
        if state == 'backed':
            return BACKED_CODE
        if state == 'evidence_withdrawn':
            return WITHDRAWN_HOLD_CODE if shift_class(candidate.entry) == VALLEY else WITHDRAWN_HOLD_PEAK_CODE
        return UNOBSERVED_CODE
    if state == 'backed':
        return BACKED_ALTERNATIVE_CODE
    if state == 'evidence_withdrawn':
        return VOIDED_ALTERNATIVE_CODE
    return LEGACY_LINE_CODE


def _explanation(primary, view, ordered):
    entry = primary.entry
    evidence = view.stations.get(primary.station_ref)
    band = '谷电' if shift_class(entry) == VALLEY else '高峰'
    window = f"[{entry.service_starts}, {entry.service_ends})"
    if evidence is not None and evidence.state == 'backed':
        return (f"复约首选 {primary.station_ref}（{band}班次）由 {len(evidence.active)} 条有效履约反馈支撑"
                f"（最近履约时刻 {evidence.last_at}）；裁决时刻 {view.at} 当班时段 {window} 仍开放、"
                f"容量 {entry.reservation_places} 满足请求，按当班可用时段与履约依据裁决为首选。")
    if evidence is not None and evidence.state == 'evidence_withdrawn':
        feedback_ids = '、'.join(fact.action_id for fact in evidence.voided) or '原履约反馈'
        withdrawal_ids = '、'.join(record.action_id for record in evidence.withdrawals) or '撤回记录'
        text = (f"首选站 {primary.station_ref} 的履约反馈（{feedback_ids}）已被撤回记录（{withdrawal_ids}）"
                f"在 {view.at} 前生效，原反馈不再影响新推荐，也不能当作可靠依据；"
                f"该站{band}当班时段在裁决时刻仍开放（窗口 {window}，容量 {entry.reservation_places}，"
                f"实测富余 {round(primary.feature.value, 3)} kW），因此按当班可用时段保留该班次，"
                f"并在回执中将依据标为已撤回/未证实。")
        recorded_peak = next(
            (other for other in ordered[1:]
             if (other_evidence := view.stations.get(other.station_ref)) is not None
             and other_evidence.state == 'backed' and shift_class(other.entry) == PEAK),
            None)
        if recorded_peak is not None:
            text += (f"未改推仍有有效履约记录的 {recorded_peak.station_ref}（高峰班次）："
                     f"那样会错过眼下还来得及的{band}班次；可用时段与履约依据联合裁决后保留当前谷电机会。")
        return text
    return (f"裁决时刻 {view.at} 没有 {primary.station_ref} 的有效履约依据，"
            f"按当班可用时段 {window}、实测富余千瓦与容量裁决该{band}班次；未知依据不记为可靠。")


def adjudicate_order(candidates, view, requested):
    """返回排序后的候选、每个站的行依据与回执裁决块。"""
    ordered = tuple(sorted(candidates, key=lambda item: adjudication_key(item, view, requested)))
    basis_by_ref = {}
    ranked = []
    for rank, candidate in enumerate(ordered):
        evidence = view.stations.get(candidate.station_ref)
        state = evidence.state if evidence is not None else 'unobserved'
        line_reason = _line_reason(candidate, evidence, rank)
        evidence_basis = evidence.basis() if evidence is not None else {
            'active_action_ids': [], 'withdrawn_action_ids': [], 'withdrawal_ids': []}
        basis = {
            'line_reason': line_reason,
            'fulfillment': {
                'identifier': candidate.station_ref,
                'basis_state': state,
                'trust': evidence.trust if evidence is not None else 0.0,
                'last_fulfilled_at': evidence.last_at if evidence is not None else None,
                'active_action_ids': list(evidence_basis['active_action_ids']),
                'withdrawn_action_ids': list(evidence_basis['withdrawn_action_ids']),
                'withdrawal_ids': list(evidence_basis['withdrawal_ids']),
                'shift_class': shift_class(candidate.entry),
                'reason_code': line_reason,
            },
        }
        basis_by_ref[candidate.station_ref] = basis
        ranked.append({'identifier': candidate.station_ref,
                       'title': candidate.entry.dispatch_title,
                       'shift_class': shift_class(candidate.entry),
                       'basis_state': state,
                       'trust': evidence.trust if evidence is not None else 0.0,
                       'reason_code': line_reason})

    primary = ordered[0] if ordered else None
    decision_code = ranked[0]['reason_code'] if ranked else 'no_candidates'
    dilemma = None
    if primary is not None:
        primary_evidence = view.stations.get(primary.station_ref)
        if (primary_evidence is None or primary_evidence.state != 'backed') and shift_class(primary.entry) == VALLEY:
            alternative = next((row for row in ranked[1:] if row['basis_state'] == 'backed' and row['shift_class'] == PEAK), None)
            if alternative is not None:
                dilemma = {
                    'type': 'preferred_valley_evidence_withdrawn_vs_recorded_peak',
                    'resolution': 'retain_open_valley_shift_with_voided_basis_disclosed',
                    'preferred_station': primary.station_ref,
                    'recorded_alternative': alternative['identifier'],
                    'note': '纯按剩余记录改推高峰站会错过仍可预约的谷电班次；维持首选则必须披露依据已撤回。',
                }
    block = {
        'policy': 'available_shift_first_then_fulfillment',
        'as_of': view.at,
        'subject': view.subject,
        'decision_code': decision_code,
        'explanation': _explanation(primary, view, ordered) if primary is not None else '没有可裁决的当班候选站点。',
        'primary': ranked[0] if ranked else None,
        'ranked': ranked,
        'withdrawals_applied': [record.describe() for record in view.withdrawals],
        'dilemma': dilemma,
    }
    return ordered, basis_by_ref, block
