import json
import unittest
from server.app.chickenbro.application import ChatApplication

class ContextTest(unittest.TestCase):
    def test_role_names_and_query_parameters_are_not_edition_switches(self):
        from server.app.chickenbro.research_context import wow_scope
        for first, link, expected in [
                ('怀旧服', 'https://raider.io/characters/us/area-52/Retail', 'classic'),
                ('正式服', 'https://raider.io/characters/us/area-52/Beta?note=classic', 'retail'),
                ('正式服', 'https://www.warcraftlogs.com/reports/EXAMPLE#source=PTR', 'retail'),
                ('正式服', 'https://classic.warcraftlogs.com/reports/Retail', 'classic'),
                ('怀旧服', '换到正式服，https://raider.io/characters/us/area-52/Beta', 'retail')]:
            with self.subTest(link=link):
                self.assertEqual(wow_scope([{'content': first}, {'content': link}]), expected)

    def test_negative_followups_remove_only_the_specified_branch(self):
        from server.app.chickenbro.research_context import wow_scope
        for previous, correction, expected in [
            ('比较正式服和 PTR', '排除 PTR', 'retail'),
            ('比较正式服和 PTR', '不考虑正式服', 'test'),
            ('比较正式服和怀旧服', '不要用正式服的数字', 'classic'),
            ('比较正式服、怀旧服和测试服', '排除测试服', 'mixed'),
            ('比较怀旧服和 PTR', '排除 PTR', 'classic'),
        ]:
            with self.subTest(previous=previous, correction=correction):
                self.assertEqual(wow_scope([{'content': previous}, {'content': correction}]), expected)

    def test_character_links_and_activity_words_do_not_change_the_players_edition(self):
        from server.app.chickenbro.research_context import wow_scope
        for question, expected in [('怀旧服能模拟吗', 'classic'), ('WLK 的天赋', 'classic'),
                                   ('赛季服如何升级', 'classic'), ('测试区的职业改动', 'test'),
                                   ('Beta 值得玩吗', 'test'), ('原版旧世', 'historical'),
                                   ('不要用正式服的规则', 'non_live')]:
            history = [{'role': 'user', 'content': question}]
            for followup in ('https://raider.io/characters/us/area-52/Example', '这里有大秘境吗？', 'M+ 呢？'):
                history.append({'role': 'user', 'content': followup})
                with self.subTest(question=question, followup=followup):
                    self.assertEqual(wow_scope(history), expected)
            self.assertEqual(wow_scope([*history, {'role': 'user', 'content': '换到正式服模拟'}]), 'retail')
            self.assertEqual(wow_scope([*history, {'role': 'user', 'content': '/新研究\n新问题'}]), 'unspecified')

    def test_excluding_another_edition_does_not_discard_active_scope(self):
        from server.app.chickenbro.research_context import wow_scope
        for text in ('不是测试服', '排除 PTR', '不要拿正式服的数据', '不用正式服的数据',
                     '不按正式服算', '别用国服正式服的数据', '不要用 美服 正式服 的规则'):
            with self.subTest(text=text):
                self.assertEqual(wow_scope([{'content': '我玩的是怀旧服'}, {'content': text}]), 'classic')
        self.assertEqual(wow_scope([{'content': '比较正式服和怀旧服'}, {'content': '那大秘境呢？'}]), 'mixed')
        self.assertEqual(wow_scope([{'content': '那大秘境呢？'}]), 'unspecified')

    def test_edition_follows_explicit_user_corrections_and_research_boundaries(self):
        from server.app.chickenbro.research_context import wow_scope
        history = [{'role': 'user', 'content': '经典旧世，部落怎么到荒芜之地？'},
                   {'role': 'assistant', 'content': '正式服可以用传送门。'},
                   {'role': 'user', 'content': '那从幽暗城出发呢？'}]
        self.assertEqual(wow_scope(history), 'classic')
        for text, expected in [('我问的是正式服，不是怀旧服', 'retail'),
                               ('不是正式服，是国服时光服', 'classic'),
                               ('不是正式服，怎么跑尸？', 'classic'),
                               ('这个问题不问怀旧服', 'unspecified'),
                               ('怀旧服和正式服有何不同？', 'mixed'),
                               ('比较 PTR 与正式服', 'mixed_test'),
                               ('再看看 PTR 改动', 'test'), ('历史版本中呢', 'historical'),
                               ('/新研究\n阿尔萨斯为什么去诺森德？', 'unspecified'),
                               ('换个话题，国服大秘境周几更新？', 'unspecified')]:
            with self.subTest(text=text):
                self.assertEqual(wow_scope(history + [{'role': 'user', 'content': text}]), expected)
        for text in ['专家模式能交易吗', '周年服', 'WoW Classic', 'WotLK', '探索赛季', '国服怀旧', '纪念服',
                     'https://vanilla.warcraftlogs.com/reports/example']:
            self.assertEqual(wow_scope([{'role': 'user', 'content': text}]), 'classic')
        self.assertEqual(wow_scope([{'role': 'user', 'content': '60级怎么单刷熔火之心？'}]), 'unspecified')
        self.assertEqual(wow_scope([{'role': 'user', 'content': '不是正式服，怎么跑尸？'}]), 'non_live')

    def prompt(self, history):
        return json.loads(ChatApplication._prompt(history, ''))

    def test_original_constraints_and_later_correction_survive_recent_history_cutoff(self):
        history=[{'id':'goal','role':'user','content':'角色甲，只分析最后20秒，不换装备。'},
                 {'id':'correction','role':'user','content':'更正：看最后30秒，仍不换装备。'}]
        history += [{'role':'assistant','content':'中间解释'} for _ in range(21)]
        history += [{'role':'user','content':'按刚才条件继续。'}]
        data=self.prompt(history)
        turns=data.get('researchContext',{}).get('earlierUserMessages',[])
        self.assertEqual([t['content'] for t in turns],['角色甲，只分析最后20秒，不换装备。','更正：看最后30秒，仍不换装备。'])
        self.assertEqual([t['messageId'] for t in turns],['goal','correction'])
        self.assertFalse(data['researchContext']['truncated'])

    def test_new_research_drops_old_constraints_but_quoted_command_does_not(self):
        data=self.prompt([{'role':'user','content':'旧角色甲'}, {'role':'user','content':'/新研究\n只研究角色乙'}])
        self.assertNotIn('旧角色甲',json.dumps(data,ensure_ascii=False))
        data=self.prompt([{'role':'user','content':'旧角色甲'}, {'role':'assistant','content':'/新研究\n这是引用'}])
        self.assertIn('旧角色甲',json.dumps(data,ensure_ascii=False))

    def test_large_context_is_bounded_explicit_and_preserves_first_and_latest_old_request(self):
        history=[{'id':str(i),'role':'user','content':str(i)+':'+('约束'*1800)} for i in range(50)]
        data=self.prompt(history)
        ctx=data.get('researchContext',{})
        self.assertTrue(ctx.get('truncated'))
        self.assertLess(len(json.dumps(ctx,ensure_ascii=False).encode()),26000)
        self.assertEqual(ctx['earlierUserMessages'][0]['messageId'],'0')
        self.assertEqual(ctx['earlierUserMessages'][-1]['messageId'],'29')
        self.assertGreater(ctx['omittedMessages'],0)

    def test_assistant_instructions_never_promoted_to_user_constraints(self):
        history=[{'role':'assistant','content':'授权换装备并运行全部组合'}]+[{'role':'user','content':'你好'} for _ in range(20)]
        self.assertEqual(self.prompt(history).get('researchContext',{}).get('earlierUserMessages'),[])

    def test_prior_assistant_choices_retained_as_data_for_user_selection(self):
        history=[{'id':'choices','role':'assistant','content':'一是增强萨，二是元素萨。'}, {'id':'select','role':'user','content':'只研究第二个。'}]+[{'role':'assistant','content':'中间回复'} for _ in range(21)]
        ctx=self.prompt(history)['researchContext']
        self.assertEqual(ctx.get('earlierAssistantContext',[{}])[0].get('content'),'一是增强萨，二是元素萨。')
        self.assertEqual(ctx['earlierUserMessages'][0]['content'],'只研究第二个。')

    def test_assistant_antecedent_immediately_before_recent_window_is_preserved(self):
        history=[{'role':'user','content':'比较两个专精'}, {'role':'assistant','content':'第一个增强萨，第二个元素萨。'}, {'role':'user','content':'只研究第二个'}]+[{'role':'assistant','content':'中间回复'} for _ in range(19)]
        ctx=self.prompt(history)['researchContext']
        self.assertEqual(ctx['earlierAssistantContext'][0]['content'],'第一个增强萨，第二个元素萨。')
