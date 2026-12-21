"""Short, deterministic history cards from owner-scoped saved queries."""
import re
from zoneinfo import ZoneInfo

from .query_commands import markdown_text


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


def format_status(rows):
    if not rows:
        return '你还没有查询记录。发送 /帮助 查看用法。'
    blocks = [f'**你在本群的最近 {len(rows)} 条查询**\n最新在前，时间为北京时间。']
    for index, (state, content, received_at, result, packet_status) in enumerate(rows, 1):
        if state == 'pending':
            status, conclusion = '等待中', '等待处理，暂无结论。'
        elif state == 'running':
            status, conclusion = '查询中', '正在查询，暂无结论。'
        elif state == 'failed' or packet_status == 'unavailable':
            status = '失败'
            conclusion = _conclusion(result) if result else '查询未完成，请重新发送查询命令。'
        elif packet_status == 'selection':
            status, conclusion = '待选择', '请选择战斗场次后重新查询。'
        else:
            status = '未完成' if packet_status in ('blocked', 'missing_context', 'stale_context') or not result else '已完成'
            conclusion = _conclusion(result)
        timestamp = received_at.astimezone(ZoneInfo('Asia/Shanghai')).strftime('%m-%d %H:%M')
        blocks.append(f'**{index}. {timestamp}**\n动作：{_short(content, 100)}\n'
                      f'状态：{status}\n结论：{conclusion}')
    return '\n\n'.join(blocks)
