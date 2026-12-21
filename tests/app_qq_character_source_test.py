import copy
import importlib
import re
import unittest

CATALOG = {'worldData': {'zones': [
    {'id':53,'name':'The Venomous Abyss','frozen':False,'partitions':[{'id':2,'name':'12.1.5','default':True}],
     'difficulties':[{'id':3,'name':'Normal'},{'id':4,'name':'Heroic'},{'id':5,'name':'Mythic'}],
     'encounters':[{'id':3470,'name':"Nek'zali the Soulcoiler"},{'id':3445,'name':'Entombed Sentinels'}]},
    {'id':55,'name':'Mythic+ Season 2','frozen':False,'partitions':[{'id':1,'name':'Season 2','default':True}],
     'difficulties':[{'id':10,'name':'Dungeon'}], 'encounters':[{'id':61762,'name':"Kings' Rest"}]},
    {'id':54,'name':'PTR Raid','frozen':False,'partitions':[{'id':1,'default':True}],
     'difficulties':[{'id':4,'name':'Heroic'}],'encounters':[{'id':1,'name':'PTR Boss'}]}]}}
CHARACTER = {'id':72040639,'name':'Giannis','hidden':False,'server':{'name':'白银之手','slug':'silver-hand','region':{'slug':'CN'}},
 'gameData': {'global':{'name':'Giannis','realm':{'name':'白银之手','slug':'silver-hand'},'race':{'name':'黑铁矮人'},
    'character_class':{'id':7,'name':'萨满祭司'},'active_spec':{'name':'元素'},'equipped_item_level':317,
    'last_login_timestamp':1788709458000}, 'talents':{'specializations':[{'specialization':{'id':262},
        'loadouts':[{'is_active':True,'selected_hero_talent_tree':{'id':56,'name':'先知'}}]}]}}}
PROFILE = {'name':'Giannis','realm':'Silver Hand','region':'cn','race':'Dark Iron Dwarf','class':'Shaman',
 'active_spec_name':'Elemental','active_spec_role':'DPS','profile_url':'https://raider.io/characters/cn/silver-hand/Giannis',
 'last_crawled_at':'2026-10-13T14:51:57Z','gear':{'item_level_equipped':327,'updated_at':'2026-10-13T14:51:58Z'}}
DETAILS = {'characterDetails':{'character':{'name':'Giannis','path':'/characters/cn/silver-hand/Giannis',
 'region':{'slug':'cn'},'realm':{'slug':'silver-hand','name':'Silver Hand','altName':'白银之手'},
 'class':{'id':7,'name':'Shaman'},'spec':{'id':262,'name':'Elemental','role':'dps'},'race':{'name':'Dark Iron Dwarf'},
 'itemLevelEquipped':327,'talentLoadout':{'heroSubTreeId':56}}}}


class CharacterSourceTest(unittest.TestCase):
    def setUp(self):
        try:
            self.module = importlib.import_module('server.app.channels.qq_official.character_source')
        except ImportError:
            self.fail('read-only character source not implemented')
        from server.app.channels.qq_official.query_commands import parse_query
        self.parse = parse_query
        self.character = copy.deepcopy(CHARACTER)
        self.profile = copy.deepcopy(PROFILE)
        self.details = copy.deepcopy(DETAILS)
        self.requests = []
        self.catalog = copy.deepcopy(CATALOG)
        self.runs = [
          {'rankPercent':75.5,'amount':10000,'spec':'Elemental','bracketData':12,'medal':'bronze',
           'startTime':1791893839574,'report':{'code':'mZBg8DbyNdTrXcFL','fightID':5}},
          {'rankPercent':99.9,'amount':20000,'spec':'Elemental','bracketData':15,'medal':'none',
           'startTime':1791883839574,'report':{'code':'mZBg8DbyNdTrXcFL','fightID':2}}]

        self.raid_runs=[{'rankPercent':86.4,'amount':1234,'spec':'Elemental',
                        'startTime':1791893839574,'report':{'code':'mZBg8DbyNdTrXcFL','fightID':5}}]

    def graphql(self, query, variables=None, **kwargs):
        self.requests.append((query, variables))
        if 'worldData' in query: return self.catalog
        if 'gameData' in query: return {'characterData':{'character':self.character}}
        result={'id':72040639}
        for alias,args in re.findall(r'(q\d+):encounterRankings\(([^)]+)\)',query):
            eid=int(re.search(r'encounterID:(\d+)',args)[1])
            diff=int(re.search(r'difficulty:(\d+)',args)[1])
            metric=re.search(r'metric:(\w+)',args)[1]
            zone=next(z for z in self.catalog['worldData']['zones'] if any(e['id']==eid for e in z['encounters']))
            ranks=copy.deepcopy(self.runs if diff==10 else self.raid_runs if eid==3470 and diff==4 else [])
            ranks=[r for r in ranks if (r.get('spec')=='Restoration') == (metric=='hps')]
            result[alias]={'zone':zone['id'],'partition':int(re.search(r'partition:(-?\d+)',args)[1]),
                           'difficulty':diff,'metric':metric,'totalKills':len(ranks),'ranks':ranks}
        return {'characterData':{'character':result}}

    def fetch(self, url):
        return self.details if '/api/characters/' in url else self.profile

    def source(self):
        return self.module.CharacterQuerySource(graphql=self.graphql, fetch=self.fetch)

    def test_chinese_realm_current_profile_and_verified_hero(self):
        result = self.source().query(self.parse('/角色查询 Giannis 白银之手'))
        p = result['profile']
        self.assertEqual((p['race'],p['class'],p['spec'],p['hero'],p['itemLevel']),
                         ('黑铁矮人','萨满祭司','元素','先知',327))
        self.assertIn('2026-10-13',p['sourceTime'])
        self.assertEqual(self.requests[0][1]['realm'],'白银之手')

    def test_exact_layer_uses_real_runs_not_highest_level_summary(self):
        r = self.source().query(self.parse('/角色大米查询 Giannis 白银之手 副本=诸王之眠 层数=12'))
        rows = r['sections'][0]['rows']
        self.assertEqual([(x['level'],x['percentile'],x['timed']) for x in rows], [(12,75.5,True)])
        call = next(q for q,_ in self.requests if 'encounterRankings' in q)
        self.assertIn('byBracket:true',call)
        self.assertIn('compare:Rankings',call)
        self.assertIn('includePrivateLogs:false',call)

    def test_raid_includes_all_patch_partitions_and_filters_boss(self):
        r = self.source().query(self.parse('/角色团本查询 Giannis 白银之手 Boss=内克扎莉 难度=英雄'))
        self.assertEqual(r['sections'][0]['rows'][0]['percentile'],86.4)
        self.assertIn('全部分区',r['sections'][0]['scope'])
        calls = [q for q,_ in self.requests if 'encounterRankings' in q]
        self.assertTrue(any('encounterID:3470' in q and 'partition:-1' in q and 'difficulty:4' in q for q in calls))
        self.assertFalse(any('encounterID:1,' in q for q in calls))

    def test_identity_mismatch_does_not_emit_other_character_facts(self):
        self.character['name'] = 'Other'
        r = self.source().query(self.parse('/角色查询 Giannis 白银之手'))
        self.assertNotIn('profile', r)
        self.assertEqual(r['sections'][0]['status'], 'identity_mismatch')

    def test_incomplete_wcl_identity_uses_only_verified_independent_facts(self):
        from server.app.channels.qq_official.query_status import character_status
        for record in ({'id':1}, {**CHARACTER,'id':False}, {**CHARACTER,'name':None},
                       {**CHARACTER,'server':{**CHARACTER['server'],'region':{'slug':None}}},
                       {**CHARACTER,'server':{**CHARACTER['server'],'slug':['wrong type']}}):
            with self.subTest(fields=list(record)):
                self.character = record
                self.requests.clear()
                result = self.source().query(self.parse('/角色查询 Giannis silver-hand'))
                self.assertEqual(result['sections'][0]['status'], 'unavailable')
                self.assertEqual(result['profile']['itemLevel'], 327)
                self.assertEqual(character_status(result)['status'], 'partial')
                self.assertFalse(any('warcraftlogs.com' in source for source in result['sources']))
                self.assertEqual(len(self.requests), 1)

    def test_conflicting_or_hidden_wcl_identity_blocks_even_on_partial_records(self):
        from unittest.mock import Mock
        for record, reason in (({'hidden':True}, 'hidden'), ({'name':'Other'}, 'identity_mismatch'),
                               ({'server':{'region':{'slug':'us'}}}, 'identity_mismatch'),
                               ({'server':{'slug':'other'}}, 'identity_mismatch')):
            with self.subTest(record=record):
                self.character = record
                source = self.source()
                source.fetch = Mock()
                result = source.query(self.parse('/角色查询 Giannis silver-hand'))
                self.assertEqual(result['sections'][0]['status'], reason)
                self.assertNotIn('profile', result)
                self.assertEqual(result['sources'], [])
                source.fetch.assert_not_called()

    def test_wrong_raider_identity_never_uses_its_item_level(self):
        self.profile['name']='Other'; self.profile['gear']['item_level_equipped']=999
        r = self.source().query(self.parse('/角色查询 Giannis 白银之手'))
        self.assertNotEqual(r.get('profile',{}).get('itemLevel'),999)

    def test_missing_layer_not_zero_and_unknown_names_return_candidates(self):
        r = self.source().query(self.parse('/角色大米查询 Giannis 白银之手 副本=诸王之眠 层数=17'))
        self.assertEqual(r['sections'][0]['status'],'no_records')
        r = self.source().query(self.parse('/角色大米查询 Giannis 白银之手 副本=不存在'))
        self.assertIn('诸王之眠',r['sections'][0]['message'])

    def test_only_explicit_null_is_a_missing_character_when_profile_is_down(self):
        from server.app.channels.qq_official.query_status import character_status
        from server.app.channels.qq_official.query_commands import format_result
        def failed_profile(*args, **kwargs):
            raise TimeoutError()
        for data in (None, {}, {'characterData':None}, {'characterData':{}},
                     {'characterData':{'character':{}}}, {'characterData':{'character':[]}},
                     {'characterData':{'character':None}}):
            with self.subTest(data=data):
                source = self.module.CharacterQuerySource(graphql=lambda *a, **kw:data, fetch=failed_profile)
                result = source.query(self.parse('/角色查询 Giannis silver-hand'))
                missing = data == {'characterData':{'character':None}}
                self.assertEqual(result['sections'][0]['status'], 'not_found' if missing else 'unavailable')
                self.assertEqual(character_status(result)['status'], 'blocked' if missing else 'unavailable')
                self.assertEqual('未找到角色' in format_result(result), missing)

    def test_legacy_history_and_new_summary_agree_on_profile_facts_and_selections(self):
        from datetime import datetime, timezone
        from server.app.channels.qq_official.query_commands import format_result
        from server.app.channels.qq_official.query_status import character_status, format_status
        when = datetime.now(timezone.utc)
        profile = {'source':'Raider.IO','class':'萨满祭司','spec':'元素','itemLevel':327}
        pick = '名称未匹配或有歧义，请使用完整名称或编号：副本甲'
        for info, outcome, state, expected in (
            (profile,'not_found','部分完成','萨满祭司 · 元素 · 327'),
            (profile,'unavailable','部分完成','萨满祭司 · 元素 · 327'),
            (profile,'no_records','已完成','萨满祭司 · 元素 · 327'),
            (None,'selection','待选择',pick),
            (None,'unavailable','失败','查询失败'),
        ):
            packet = {'identity':'Alice','profile':info,
                      'sections':[{'title':'WCL','status':outcome,'message':pick}]}
            summary = character_status(packet)
            for version in (summary,{}):
                with self.subTest(outcome=outcome,old=not version):
                    reply = format_status([('done','/角色查询 Alice 服',when,format_result(packet),
                        version.get('status'),'character',version.get('conclusion'))])
                    self.assertIn('状态：'+state,reply)
                    self.assertIn(expected,reply)

    def test_provider_failure_redacts_errors_and_differs_from_no_records(self):
        def fail(*args,**kwargs): raise RuntimeError('secret-token')
        r = self.module.CharacterQuerySource(graphql=fail,fetch=fail).query(self.parse('/角色查询 Giannis 白银之手'))
        self.assertIn('unavailable',str(r))
        self.assertNotIn('secret-token',str(r))

    def test_missing_percentile_and_bad_run_scope_are_not_valid_scores(self):
        self.runs[0]['rankPercent']=None
        self.runs[1]['bracketData']=True
        r = self.source().query(self.parse('/角色大米查询 Giannis 白银之手 副本=诸王之眠'))
        self.assertEqual(r['sections'][0]['rows'],[])
        self.assertEqual(r['sections'][0]['status'],'partial')

    def test_missing_supported_difficulty_returns_explicit_result(self):
        r = self.source().query(self.parse('/角色团本查询 Giannis 白银之手 难度=随机团队'))
        self.assertTrue(r['sections'])
        self.assertIn('难度',str(r['sections']))

    def test_multiple_current_raids_still_return_default_summary(self):
        other=copy.deepcopy(self.catalog['worldData']['zones'][0])
        other.update(id=56,name='Another Live Raid')
        self.catalog['worldData']['zones'].append(other)
        r=self.source().query(self.parse('/角色查询 Giannis 白银之手'))
        self.assertFalse(any(s.get('status')=='selection' for s in r['sections']))

    def test_raid_score_has_record_time_and_healer_uses_hps(self):
        self.raid_runs=[{'rankPercent':90.1,'spec':'Restoration','amount':400,'startTime':1791893839574,
                         'report':{'code':'mZBg8DbyNdTrXcFL','fightID':5}}]
        r=self.source().query(self.parse('/角色团本查询 Giannis 白银之手 Boss=内克扎莉 难度=英雄'))
        rows=[row for s in r['sections'] for row in s['rows']]
        self.assertEqual(rows[0]['metric'],'HPS')
        self.assertEqual(rows[0]['recordedAt'],1791893839574)


if __name__ == '__main__': unittest.main()
