"""Run after the official suite on the isolated cloud PostgreSQL instance only."""
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import psycopg

import deploy


def exercise(db):
    # No real groups, principals, event delivery, configuration or service calls.
    target = deploy.DB['qqbot']
    state = SimpleNamespace(db=target)
    config = {'approvedGroupBindings':{'1127827451':'first', '699343722':'second'}}
    for table in ('official_group_revocations','principals','inbox','official_queries','outbox'):
        db.execute(f'CREATE TEMP TABLE {table} AS SELECT * FROM qq_channel.{table} WITH NO DATA')

    def query(scope, sql):
        assert target == scope and sql.startswith('SELECT ')
        rows = db.execute(sql.replace('qq_channel.', 'pg_temp.')).fetchall()
        assert len(rows) <= 1
        return json.dumps(rows[0][0] if rows else None)

    def allowed():
        with patch.object(deploy,'pinned',return_value=config), patch.object(deploy,'query',side_effect=query):
            try:
                deploy.RemainingGroupRecovery.validate_channel(state)
                return True
            except RuntimeError as exc:
                if 'revoked group not isolated' not in str(exc):
                    raise
                return False

    db.execute("INSERT INTO pg_temp.principals(bot_id,group_id,enabled) VALUES "
               "('bot','first',true), ('bot','second',true)")
    assert not allowed()
    db.execute("INSERT INTO pg_temp.official_group_revocations(bot_id,group_id) VALUES ('bot','first')")
    assert not allowed()
    db.execute("UPDATE pg_temp.principals SET enabled=false WHERE group_id='first'")
    assert allowed()
    iid = db.execute("""INSERT INTO pg_temp.inbox(id,group_id,state)
                        VALUES(gen_random_uuid(),'first','running') RETURNING id""").fetchone()[0]
    assert not allowed()
    db.execute("UPDATE pg_temp.inbox SET state='failed'")
    db.execute('INSERT INTO pg_temp.official_queries(inbox_id) VALUES(%s)', (iid,))
    assert not allowed()
    db.execute("UPDATE pg_temp.official_queries SET completed_at=now()")
    db.execute("INSERT INTO pg_temp.outbox(inbox_id,state) VALUES(%s,'pending')", (iid,))
    assert not allowed()
    db.execute("UPDATE pg_temp.outbox SET state='sending'")
    assert not allowed()
    db.execute("UPDATE pg_temp.outbox SET state='uncertain'")
    assert allowed()
    db.execute("INSERT INTO pg_temp.official_group_revocations(bot_id,group_id) VALUES ('bot','second')")
    assert not allowed()


def old_reader(db):
    # The old gateway actually reads only these five columns. Its code is
    # pinned by the pre-upgrade inventory. Feed it real suite result packets.
    path = deploy.OLD_QQ / 'server/app/channels/qq_official/query_status.py'
    assert deploy.digest(path) == '436c433afdc76855cb5b758aa7a3f4fdff0ca9aa5aeb39834778a1da27a6b998'
    sys.path.insert(0,str(deploy.OLD_QQ))
    from server.app.channels.qq_official import query_status
    assert query_status.__file__ == str(path)
    rows = db.execute("""SELECT DISTINCT ON (q.result_packet->>'characterStatus')
        q.result_packet->>'characterStatus', i.state,i.content,i.received_at,q.result_text,q.result_packet->>'status'
        FROM qq_channel.official_queries q JOIN qq_channel.inbox i ON i.id=q.inbox_id
        WHERE q.result_packet->>'schema'='qq-character-v1'
          AND q.result_packet->>'characterStatus' IN ('partial','selection')
        ORDER BY q.result_packet->>'characterStatus',i.received_at DESC""").fetchall()
    assert {r[0] for r in rows} == {'partial','selection'}
    for row in rows:
        text = query_status.format_status([row[1:]])
        assert '状态：未完成' in text and '请选择战斗场次' not in text


if __name__ == '__main__':
    deploy.require(__debug__ and os.geteuid() != 0, 'use non-root cloud test user')
    with psycopg.connect(os.environ['QQ_OFFICIAL_TEST_DSN'], autocommit=True) as connection:
        dbid = connection.execute("SELECT current_database(),inet_server_addr() IS NULL").fetchone()
        deploy.require(dbid == ('chickenbro_qq_official_tests',True),'isolated official database required')
        with connection.transaction(force_rollback=True):
            old_reader(connection)
            exercise(connection)
    print('old gateway reads both outcomes conservatively, nine removal scenarios passed, rolled back')
