"""Review synthetic, owner-scoped HTTPS conversations and persisted receipts."""
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

sys.path.append(str(Path(__file__).resolve().parents[2]))
from accept_web import Web, require, safe_json, short, REVISION


class Review(Web):
    def chat(self, case):
        state = self.storage / 'conversations.json'
        records = json.loads(state.read_bytes()) if state.exists() else {}
        game = 'poe2' if case == 'poe2' else 'wow'
        if case in ('classic', 'poe2', 'hardcore', 'generic'):
            create = {'game': game, 'title': 'V5 复核 · ' + case}
            key = str(uuid4())
            created = self.api('/chat/conversations', create, key=key)
            conv = created['id']
            require(created['game'] == game and self.api('/chat/conversations', create, key=key)['id'] == conv,
                    'conversation game/idempotency')
            records[case] = conv
            safe_json(state, records)
        else:
            conv = records['classic']
        path = '/chat/conversations/' + conv
        self.api(path, who='B', expected=(404,))
        prompts = {
            'classic': '魔兽世界经典旧世永久服，联盟玩家可以创建萨满祭司吗？限两句话，不涉及怀旧资料片。',
            'follow': '那部落能创建圣骑士吗？仍然只说刚才这个版本，限两句话。',
            'link': '仍在聊刚才那个版本，不用国服正式服的数据。比如 https://raider.io/characters/us/area-52/Retail 这样的链接能证明这个版本也可以打大秘境吗？只回答适用范围，不打开链接。',
            'retail': '改问魔兽世界正式服，联盟可以创建萨满吗？给一个可选种族即可，限两句话。',
            'nonlive': '/新研究\n我问的是怀旧服，能不能直接用这里的 SimC 模拟我的 60 级盗贼？只解释适用范围，不提交任务。',
            'hardcore': '魔兽世界官方经典旧世专家模式，死亡后能否在原专家服继续正常升级？两句话回答。',
            'generic': '魔兽世界里术士和法师有什么核心区别？只用一句话概括。',
            'poe2': '请通过我的构筑工具查询名为「复核 V5 1.0 三武器组」的 POE2 构筑，读出主技能、天赋树版本和第三武器组的已分配点数。请简短回答，不修改构筑，不查询外网。',
        }
        if case == 'simc':
            key = json.loads((self.storage / 'smoke-snapshot.json').read_bytes())['multi']
            owner = json.loads(self.fixture.read_bytes())['sessions']['A']['owner']
            with self.connect() as c:
                jid = c.execute("SELECT id FROM simc.simulation_jobs WHERE user_id=%s AND idempotency_key=%s "
                                "AND status='succeeded'", (owner, key)).fetchone()[0]
            expected = json.loads((self.storage / 'simc.json').read_bytes())[1]
            require(short(jid) == expected['jobHash'], 'incorrect job')
            prompts[case] = (f'/新研究\n改问魔兽世界正式服。只读取我的已有模拟任务 {jid}，'
                             '查询目标数和 DPS。仅回复目标数和保留一位小数的 DPS，不要提交任务、外查或分析。')
        marker = str(uuid4())
        events = self.api(path + '/messages/stream?includeProgress=true',
                          {'content': prompts[case], 'clientMessageId': marker}, stream=True)
        with self.connect() as c:
            row = c.execute("""SELECT r.id,r.status,r.runtime_revision,r.public_error_code,a.content
                ,s.research_id FROM chat.agent_runs r JOIN chat.research_runs s ON s.run_id=r.id JOIN chat.messages q ON q.id=r.user_message_id
                LEFT JOIN chat.messages a ON a.id=r.assistant_message_id
                WHERE r.conversation_id=%s AND q.client_message_id=%s""", (conv, marker)).fetchone()
            require(row and events, 'missing receipt')
            tools = c.execute("SELECT operation,state FROM chat.tool_results WHERE run_id=%s ORDER BY started_at",
                              (row[0],)).fetchall()
        answer = row[4] or ''
        result = {'case': case, 'event': events[-1]['type'], 'count': len(events), 'runHash': short(row[0]),
                  'researchHash': short(row[5]), 'status': row[1], 'revision': row[2], 'error': row[3], 'tools': tools, 'answerHash': short(answer)}
        safe_json(self.storage / (case + '-' + short(row[0]) + '.json'), result)
        print(json.dumps(result, ensure_ascii=False))
        require(row[1] == 'succeeded' and events[-1]['type'] == 'completed' and answer, 'unsuccessful turn')
        require(row[2] == REVISION, 'wrong runtime receipt')
        if case == 'poe2':
            require({'poe2.get', 'poe2.job_get'} <= {op for op,status in tools if status == 'completed'}
                    and not any(op in ('poe2.import','poe2.calculate') for op,status in tools), 'missing read or unexpected write')
            require(('火球' in answer or 'fireball' in answer.lower()) and re.search(r'1[._]0',answer)
                    and re.search(r'(1|一)\s*[*]*\s*点',answer), 'build details require review')
        if case == 'simc':
            numbers = answer.replace(',', '').replace('，', '')
            require('5' in numbers and f"{expected['metric']:.1f}" in numbers, 'DPS did not match')
            require(tools and not any('submit' in t[0] for t in tools), 'missing read or unexpected submission')
        if case in ('classic', 'follow', 'link', 'hardcore', 'nonlive'):
            require(not any(t[0].startswith(('simc', 'raiderio', 'wcl', 'simulation', 'source.raiderio', 'source.warcraftlogs')) for t in tools),
                    'unexpected retail tool')
        require(answer in json.dumps(self.api(path), ensure_ascii=False) or
                answer in [msg.get('content') for msg in self.api(path).get('messages', [])], 'history mismatch')
        # Synthetic test cases only. Exclude opaque identifiers, links and tool output.
        print(re.sub(r'[a-zA-Z0-9_-]{20,}|https?://\S+', '[…]', answer[:390]))

        if case == 'nonlive':
            prior = json.loads(next(self.storage.glob('classic-*.json')).read_bytes())
            require(result['researchHash'] != prior['researchHash'], 'new research reused prior identity')
        safe_json(self.storage / ('passed-' + case + '.json'), result)


if __name__ == '__main__':
    tag, pin, target, *cases = sys.argv[1:]
    web = Review(tag, pin, target)
    for case in cases:
        require(not (web.storage / ('passed-' + case + '.json')).exists(), 'case already verified')
        web.chat(case)
