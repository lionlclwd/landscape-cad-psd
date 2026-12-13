"""Normalize the collected Zhejiang and national landscape standards evidence."""
import argparse
import hashlib
import json
import re
from pathlib import Path

from _io_utils import configure_utf8_stdio


ZHEJIANG_NUMBERS = {
    '公共建筑无障碍设计标准': 'DBJ33/T1298-2023',
    '城市居住区无障碍设施设计标准': 'DBJ33/T1267-2022',
    '城市建筑工程停车场': 'DBJ33/T1021-2023',
    '既有建筑无障碍改造设计标准': 'DBJ33/T1281-2022',
    '海绵城市建设区域评估标准': 'DBJ33/T1287-2022',
    '绿道设计与施工技术规程': 'DB33/T1130-2016',
    '透水混凝土路面应用技术规程-DBJ33': 'DBJ33/T1153-2026',
    '透水混凝土路面应用技术规程-DB33': 'DB33/T1153-2018',
    '无障碍设施施工质量验收标准': 'DBJ33/T1356-2025',
}


def sha256(file):
    return hashlib.file_digest(file.open('rb'), 'sha256').hexdigest()


def local_pdf_record(path):
    return {'path': path.as_posix(), 'sha256': sha256(path), 'bytes': path.stat().st_size}


def standard_number(record, filename):
    for prefix, number in ZHEJIANG_NUMBERS.items():
        if filename.startswith(prefix):
            return number
    value = record.get('standard_number')
    if value == '局部修订':
        return 'CJJ/T135-2009（2023年局部修订）'
    return value


def published_status(number, text):
    if number == 'DBJ33/T1153-2026':
        return '现行', '2026-09-01', '替代 DB33/T1153-2018'
    if number == 'DB33/T1153-2018':
        return '已废止', '2018-12-01', '2026-09-01 起由 DBJ33/T1153-2026 替代'
    if number == 'DBJ33/T1021-2023':
        return '现行待项目复核', '2024-03-01', '替代 DB33/1021-2013'
    if number == 'DBJ33/T1356-2025':
        return '现行待项目复核', '2026-05-01', None
    if number == 'GB55014-2021':
        return '现行强制性工程建设规范', '2022-01-01', None
    if number == 'CJJ/T135-2009（2023年局部修订）':
        return '现行版本含2023局部修订，项目复核', '2023-11-01', None
    found = re.search(r'自\s*(\d{4}年\d{1,2}月\d{1,2}日)', text)
    if found:
        parts = re.findall(r'\d+', found.group(1))
        date = f'{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}'
    else:
        found = re.search(r'(\d{4})-(\d{2})-(\d{2})', text)
        date = f'{found.group(1)}-{found.group(2)}-{found.group(3)}' if found else None
    if number == 'GB/T50858-2024':
        return '已核发布信息，现行状态及条文适用性按工程复核', date, '替代 GB50858-2013'
    return '已核发布信息，现行状态需工程当期核实', date, None


def publication_date(text):
    dates = re.findall(r'(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日', text)
    if dates:
        year, month, day = dates[-1]
        return f'{int(year):04d}-{int(month):02d}-{int(day):02d}'
    match = re.search(r'发文日期：\s*(\d{4}-\d{2}-\d{2})', text)
    return match.group(1) if match else None


def main():
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--checked-at', default='2026-12-09')
    args = parser.parse_args()
    records = []
    pdf_dir = args.source
    for source_json in sorted(pdf_dir.glob('*.source.json')):
        source = json.loads(source_json.read_text('utf-8'))
        number = standard_number(source, source_json.stem)
        pdf_name = source_json.name.removesuffix('.source.json') + '.pdf'
        pdf = pdf_dir / pdf_name
        if not pdf.is_file():
            raise FileNotFoundError(pdf)
        status, implementation, replacement = published_status(
            number, source.get('announcement_text', ''))
        if number is None:
            raise ValueError(f'Missing normalized standard number: {source_json.name}')
        announcement = source.get('announcement_url')
        listing = source.get('listing_url')
        if not announcement and not listing:
            raise ValueError(f'Missing public publication source: {source_json.name}')
        records.append({
            'number': number, 'title': source['title'],
            'jurisdiction': '浙江省' if number.startswith('DB') else '国家/行业',
            'publication_url': announcement or listing,
            'publication_date': source.get('publication_date') or publication_date(
                source.get('announcement_text', '')),
            'implementation_date': implementation,
            'current_status_on_checked_at': status,
            'checked_at': args.checked_at,
            'replacement_or_transition': replacement,
            'publication_evidence': '官方发布页面及公告字段已核，具体项目适用仍按工程日期和主管部门复核',
            'pdf_evidence': local_pdf_record(pdf),
            'full_text_review': '需逐条核验原文才可用于数值合规判定',
            'rule_inputs_missing': '请提供城市、项目类型与用地、设计阶段和项目基准日期后按适用范围筛选',
        })
    playground_records = [
        ('GB34272-2025', '小型游乐设施安全规范',
         '7805FEA37A786855A3B9F9E72934183B', '2025-10-31', '2026-05-01'),
        ('GB/T27689-2025', '小型游乐设施 滑梯',
         '47A22D743E0D30A1ADA8335F76F63338', '2025-08-29', '2026-03-01'),
        ('GB/T41855-2022', '小型游乐设施 转椅',
         '6C8742C6BBAC823855A440DFFC9CCCEB', '2022-10-14', '2023-02-01'),
        ('GB/T34021-2017', '小型游乐设施 摇马和跷跷板',
         '7F1EA8882E19DF5740B7B65C92DE1C88', '2017-09-29', '2018-04-01'),
    ]
    for number, title, hcno, publication, implementation in playground_records:
        records.append({
            'number': number, 'title': title, 'jurisdiction': '国家',
            'publication_url': 'https://openstd.samr.gov.cn/bzgk/gb/newGbInfo?hcno=' + hcno,
            'publication_date': publication, 'implementation_date': implementation,
            'current_status_on_checked_at': '现行，国家标准信息公共服务平台记录',
            'checked_at': args.checked_at, 'replacement_or_transition': None,
            'publication_evidence': '国家标准信息公共服务平台标准号、中文名称、状态、发布日期与实施日期字段已核对',
            'pdf_evidence': None,
            'full_text_review': '官方在线预览在当前环境无法查看全文，条款及设备几何要求需从正式文本与产品资料核验',
            'rule_inputs_missing': '需核验设施型号、年龄段、安装高度、冲击吸收地面、跌落空间与产品认证资料',
        })
    result = {
        'as_of': args.checked_at,
        'scope': '浙江省通用起始登记表，按项目城市、类型、用地与基准日逐项筛选；不声称覆盖全省所有现行文件',
        'precedence': ['适用强制性工程建设规范', '适用国家/行业标准及公告中的局部修订',
                      '浙江省工程建设标准', '项目城市现行规划条件和技术规定'],
        'status_note': '发布状态依公告原文和页面核查记录整理。未核对每一份 PDF 的所有被替代条文，具体工程必须查替代、废止及过渡条款。',
        'records': records,
        'reviewed_excerpts': [
            {'number': 'GB 55014-2021', 'clause': '3.2.4', 'topic': '场地与园路排水坡度',
             'verified_source': '规范依据/官方原文/园林绿化工程项目规范-GB55014-2021.pdf',
             'verified_page': 10, 'applicability': '适用的园林场地和园路排水设计；复核实际标高与排水出路',
             'strength': '规范原文用语需查具体对象和条款层级，不能将示意彩图作为验算证据'},
            {'number': 'GB 55014-2021', 'clause': '3.3.3、3.5.3', 'topic': '植物和儿童活动空间安全',
             'verified_source': '规范依据/官方原文/园林绿化工程项目规范-GB55014-2021.pdf',
             'verified_pages': [11, 12], 'applicability': '儿童活动场地和设施周边的植物毒性、尖刺与构件锐角检查',
             'strength': '按规范原文语气和适用对象分别判断'},
            {'number': 'GB 51192-2016', 'clause': '8.6.3-8.6.5、8.6.7(2)', 'topic': '儿童活动设施与戏水池',
             'verified_source': '规范依据/官方原文/公园设计规范-GB51192-2016.pdf',
             'verified_pages': [38, 39], 'applicability': '公园儿童活动区及戏水设施设计，区分学龄年龄设施要求',
             'strength': '宜和应分别作为建议和要求。水深最大值仅用于适用的儿童戏水池条文'},
            {'number': 'GB 55019-2021', 'clause': '2.9.5', 'topic': '公共空间无障碍停车位',
             'verified_source': '规范依据/官方原文/建筑与市政工程无障碍通用规范-GB55019-2021.pdf',
             'verified_page': 10, 'applicability': '条文所列城市广场、公共绿地、街道等公共场所，按其总停车位计算',
             'strength': '强制性工程建设规范的适用范围和计算基数依原文执行'},
            {'number': 'DBJ33/T1021-2023', 'clause': '1.0.2、4.4.14', 'topic': '浙江配建范围与车库无障碍车位',
             'verified_source': '规范依据/官方原文/城市建筑工程停车场（库）设置规则和配建指标标准-DBJ33_T1021-2023.pdf',
             'verified_pages': [1, 17], 'applicability': '1.0.2 排除适用情形仅针对配建指标；建筑工程停车场库按现行无障碍标准设置',
             'strength': '原文条款已由页面图像复核；配建数量依城市、用途和项目条件判定'},
        ],
        'unreviewed_inputs': ['各项目停车配建的城市、用途、地类、共享停车、公共交通区位等表格条件',
                              '材料产品、防滑、冻融、荷载与结构参数',
                              '建筑防火道路和消防登高场地条件',
                              '无障碍通路实测坡度、净宽、高差与连续性',
                              '海绵设施设计重现期、土壤、地下水、排水和溢流标高'],
    }
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), 'utf-8')
    print(json.dumps({'standards': len(records), 'reviewed_excerpts': len(result['reviewed_excerpts']),
                      'output': str(args.output.resolve())}, ensure_ascii=False))


if __name__ == '__main__':
    main()
