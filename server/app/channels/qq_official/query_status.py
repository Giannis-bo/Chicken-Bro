"""Short, deterministic history cards from owner-scoped saved queries."""
import re
from zoneinfo import ZoneInfo

from .query_commands import markdown_text, score_text


def _short(text, limit):
    text = re.sub(r'\\([\\`*_{}\[\]()#+|>~.-])', r'\1', text)
    text = re.sub(r'\[([^\]]+)\]\(https?://[^)]+\)', r'\1', text)
    text = re.sub(r'https?://\S+', 'WCL报告', text)
    text = re.sub(r'[*`]', '', text)
    text = ' '.join(text.split())
    escaped = markdown_text(text, limit + 1)
    return escaped if len(escaped) <= limit else escaped[:limit - 1].rstrip('\\') + '…'


def _conclusion(text):
    # Keep the first substantive paragraph, omitting headings, metadata and links.
    # This also works for historical records without a structured result packet.
    for paragraph in re.split(r'\n\s*\n', str(text or '').strip()):
        lines = []
        for line in paragraph.splitlines():
            line = line.strip()
            if not line or line.startswith(('#', '来源：', '查询时间：', '发送：', '详情：')):
                continue
            if re.fullmatch(r'\*\*[^*]+\*\*', line):
                continue
            if re.fullmatch(r'\[[^\]]+\]\(https?://[^)]+\).*', line):
                continue
            lines.append(line)
        if lines:
            return _short(' '.join(lines), 220)
    return '查询已结束，但未保存结论，请重新查询。'


def character_status(packet):
    """Retain just the state and one useful fact, never a source packet or report URL."""
    sections = packet.get('sections', [])
    statuses = {s.get('status') for s in sections}
    row = next((r for s in sections if s.get('status') in ('ok','partial')
                for r in s.get('rows', []) if r.get('name')), None)
    profile = packet.get('profile') or {}
    facts = [str(profile[k]) for k in ('class','spec','itemLevel') if profile.get(k)]
    profile_failed = profile.get('source') == '角色资料查询失败'
    if row:
        fields = [row['name'], '+'+str(row['level']) if row.get('level') is not None else row.get('difficulty'),
                  row.get('spec'), row.get('metric'), score_text(row.get('percentile'))]
        fact = ' · '.join(str(value) for value in fields if value)
    elif facts:
        fact = '角色资料 · ' + ' · '.join(facts)
    else:
        fact = ''
    if 'identity_mismatch' in statuses or 'hidden' in statuses:
        status, text = 'blocked', ('来源角色身份不一致，未展示数据' if 'identity_mismatch' in statuses
                                   else '角色公开查询不可用')
    elif fact and (profile_failed or statuses - {'ok','no_records'}):
        status, text = 'partial', fact + '。部分来源未返回完整记录。'
    elif 'not_found' in statuses:
        status, text = 'blocked', '未找到角色。'
    elif 'unavailable' in statuses or (profile_failed and 'no_records' not in statuses):
        status, text = 'unavailable', '查询失败，请稍后重试。'
    elif 'selection' in statuses:
        status = 'selection'
        text = next((s['message'] for s in sections if s.get('message')), '请使用完整名称重新查询。')
    elif 'partial' in statuses or profile_failed:
        status, text = 'partial', '来源返回不完整，暂无可核实的记录。'
    elif fact or 'no_records' in statuses:
        status, text = 'ready', fact or '暂无公开记录。'
    else:
        status, text = 'blocked', '暂无可核实的记录。'
    return {'schema': 'qq-character-v1', 'status': status, 'conclusion': _short(text, 220)}


def _legacy_character(result):
    # Older queries only saved format_result's Markdown. Read a scored fight rather
    # than returning just the partition and percentile headings before it.
    row = re.search(r'(?m)^\*\*1\. (.+)\*\*\n +([^\n]+)', result)
    incomplete = '来源返回不完整' in result or '查询失败' in result
    if row:
        return ('partial' if incomplete else 'ready'), _short(row[1] + ' · ' + row[2], 220)
    for reason in ('来源角色身份不一致，未展示数据','来源角色身份不一致','角色公开查询不可用','未找到角色'):
        if reason in result.splitlines():
            return 'blocked', reason
    if '查询失败' in result:
        return 'unavailable', '查询失败，请稍后重试。'
    if '暂无公开记录' in result:
        return 'ready', '暂无公开记录。'
    return ('partial' if incomplete else None), None


def format_status(rows):
    if not rows:
        return '你还没有查询记录。发送 /帮助 查看用法。'
    blocks = [f'**你在本群的最近 {len(rows)} 条查询**\n最新在前，时间为北京时间。']
    for index, (state, content, received_at, result, packet_status, kind, summary) in enumerate(rows, 1):
        is_character = kind in ('character','raid','mplus')
        if is_character and not packet_status and state == 'done' and result and result.startswith('# '):
            packet_status, summary = _legacy_character(result)
        if state == 'pending':
            status, conclusion = '等待中', '等待处理，暂无结论。'
        elif state == 'running':
            status, conclusion = '查询中', '正在查询，暂无结论。'
        elif state == 'failed' or packet_status == 'unavailable':
            status = '失败'
            conclusion = (summary or _conclusion(result)) if result else '查询未完成，请重新发送查询命令。'
        elif packet_status == 'partial' and is_character:
            status, conclusion = '部分完成', summary or _conclusion(result)
        elif packet_status == 'selection' and is_character:
            status, conclusion = '待选择', summary or _conclusion(result)
        elif packet_status == 'selection':
            status, conclusion = '待选择', '请选择战斗场次后重新查询。'
        else:
            status = '未完成' if packet_status in ('blocked', 'missing_context', 'stale_context') or not result else '已完成'
            conclusion = summary or _conclusion(result)
        timestamp = received_at.astimezone(ZoneInfo('Asia/Shanghai')).strftime('%m-%d %H:%M')
        blocks.append(f'**{index}. {timestamp}**\n动作：{_short(content, 100)}\n'
                      f'状态：{status}\n结论：{conclusion}')
    return '\n\n'.join(blocks)
