"""Reconcile measured landscape costs against a separately established scope and limits."""

import argparse
import json
import sys
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path


CENT = Decimal('0.01')


def number(value, field):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f'{field} 必须是数字') from exc
    if not result.is_finite() or result <= 0 or result > Decimal('1e15'):
        raise ValueError(f'{field} 必须是有效正数，未知填 null')
    return result


def money(value):
    return format(value.quantize(CENT,rounding=ROUND_HALF_UP), 'f')


def text(record, key):
    value = record.get(key)
    if not isinstance(value,str) or not value.strip():
        raise ValueError(f'缺少 {key}')
    return value.strip()


def reconcile(config):
    basis = text(config,'basis')
    zones = config.get('zones')
    if not isinstance(zones,dict) or not zones or not isinstance(config.get('items'),list):
        raise ValueError('须提供独立分区范围及计量行')
    expected, seen, totals, categories = {}, set(), defaultdict(Decimal), defaultdict(Decimal)
    issues, pending, priced = [], [], []
    for zone, spec in zones.items():
        required = spec.get('required')
        if not zone.strip() or not isinstance(required,list) or not required:
            raise ValueError('各区须独立列出应计对象 ID')
        for identity in required:
            if not isinstance(identity,str) or not identity.strip() or identity.strip() in expected:
                raise ValueError('应计对象 ID 为空或重复')
            expected[identity.strip()] = zone
    for row in config['items']:
        identity, zone, category, unit = (text(row,field) for field in ('id','zone','category','unit'))
        if identity in seen or expected.get(identity) != zone:
            raise ValueError(f'{identity} 重复计价、越界或分区不符')
        seen.add(identity)
        quantity = number(row['quantity'],identity) if row.get('quantity') is not None else None
        rate = number(row['unit_cny'],identity) if row.get('unit_cny') is not None else None
        if quantity is not None and unit in ('株','盆','个','套','棵','丛') and quantity != quantity.to_integral_value():
            raise ValueError(f'{identity} 点数不是整数')
        if quantity is None or rate is None or not isinstance(row.get('source'),str) or not row['source'].strip():
            pending.append(f'{zone}/{identity} 缺工程量、单价或量价依据')
            continue
        amount = Decimal(money(number(quantity*rate,identity)))
        if amount==0:
            raise ValueError(f'{identity} 行价不足半分，须核单位与数量')
        totals[zone] += amount
        categories[category] += amount
        priced.append(dict(row, amount_cny=money(amount)))
    pending.extend(f'{expected[item]}/{item} 漏项' for item in sorted(expected.keys()-seen))
    total = sum(totals.values(), Decimal(0))

    def summary(name, spec, amount):
        result = dict(known_cny=money(amount))
        for field in ('limit_cny','declared_cny'):
            if spec.get(field) is None:
                continue
            reference = number(spec[field],field)
            if reference != reference.quantize(CENT):
                raise ValueError(f'{field} 须精确到分')
            difference = amount-reference
            result[field] = money(reference)
            if field == 'limit_cny':
                if difference > 0:
                    issues.append(f'{name} 已核部分超限 {money(difference)} 元')
                result['balance_cny'] = None if pending else money(-difference)
            elif difference != 0:
                issues.append(f'{name} 已核分项减列示合计为 {money(difference)} 元')
        return result

    if config.get('limit_cny') is None:
        pending.append('未给全案限额，只核算已知项，不判断达标')
    by_zone = {zone:summary(zone,spec,totals[zone]) for zone,spec in zones.items()}
    overall = summary('全案',config,total)
    area = config.get('area_m2')
    if area is not None:
        area = number(area,'area_m2')
        overall['area_m2'] = str(area)
        overall['cny_per_m2'] = None if pending else money(total/area)
    return dict(status='review' if issues or pending else 'within_declared_scope',basis=basis,overall=overall,
                zones=by_zone,categories={name:money(cost) for name,cost in categories.items()},items=priced,
                issues=issues,pending=pending)


def unique_fields(pairs):
    result = {}
    for field,value in pairs:
        if field in result:
            raise ValueError(f'重复字段或分区 {field}')
        result[field] = value
    return result


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config',type=Path)
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    try:
        inputs = json.loads(args.config.read_text('utf-8-sig'),parse_float=Decimal,object_pairs_hook=unique_fields)
        report = reconcile(inputs)
        payload = json.dumps(report,ensure_ascii=False,default=str,indent=2)
        if args.output:
            with args.output.open('x',encoding='utf8') as stream:
                stream.write(payload+'\n')
        print(payload)
        sys.exit(1 if report['status']=='review' else 0)
    except (ValueError,TypeError,AttributeError,InvalidOperation,OSError) as exc:
        print(f'计量输入错误：{exc}',file=sys.stderr)
        sys.exit(2)
