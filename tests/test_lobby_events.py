import tempfile
import unittest
from pathlib import Path

from lobby_sim_fixture import Harness, room
from mcpywrap_core.runtime.lobby.game import Shop


class LobbyEventsTests(unittest.TestCase):
    def test_EVENT_01_02_03_04_07_source_unsubscribe_priority(self):
        for kind, event, payload in [
            ('login', 'lobbyGoodBuySucServerEvent', {'eid': 'b', 'buyItem': False}),
            ('lobby-buy', 'lobbyGoodBuySucServerEvent', {'eid': 'b', 'buyItem': True}),
            ('store-buy', 'StoreBuySuccServerEvent', {'playerId': 'b'}),
            ('urge', 'UrgeShipEvent', {'playerId': 'b'}),
        ]:
            with self.subTest(kind=kind, event=event, payload=payload), \
                 tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                with room(tmp_path) as service:
                    h = Harness(service)
                    system = h.game.api.GetServerSystemCls()()
                    output = []

                    def on_event(args):
                        output.append(args)

                    def first(args):
                        output.append('priority')

                    system.ListenForEvent('custom', 'sys', event, system, output.append)
                    system.ListenForEvent('engine', 'sys', event, system, first, priority=1)
                    for _ in range(2):
                        system.ListenForEvent('engine', 'sys', event, system, on_event)
                    if kind == 'login':
                        with self.assertRaisesRegex(ValueError, 'ui_not_ready'):
                            service.schedule(kind, 22)
                        service.login(22)
                        service.login(22)
                    else:
                        service.command('event', dict(uid=22, event=kind))
                    (item,) = service.events
                    result = h.tick(event=item[0])['event']
                    self.assertTrue(result['callbacks_completed'] == result['listeners'] == 2)
                    self.assertTrue(not result['engine_origin_verified'] and output == ['priority', payload])
                    self.assertFalse(service.db.status()['pending_orders'])
                    system.UnListenForEvent('engine', 'sys', event, system, on_event)
                    self.assertEqual(h.tick(event=item[0])['event']['listeners'], 1)
                    system.Destroy()
                    self.assertEqual(h.tick(event=item[0])['event']['listeners'], 0)

    def test_EVENT_05_06_08_10_missed_notification_duplicate_order_and_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with room(tmp_path) as service:
                opts = dict(uid=11, cmd='unknown-command', event='none', request_id='idempotent')
                first = service.command('buy', opts)
                self.assertTrue(not service.events and not service.db.versions(11))
                self.assertTrue(service.command('buy', opts)['replay'])
                service.login(11)
                (order,) = service.db.orders(11)['entity']['orders']
                self.assertTrue(first['order_id'] == order['order_id'] and order['cmd'] == 'unknown-command')
                for code in (0, 5):
                    service.command('event', dict(uid=11, event='store-buy'))
                    self.assertEqual(
                        service.db.write(11, [dict(key='p', value=2)], order_id=order['order_id'])['code'], code
                    )
                self.assertEqual(service.db.versions(11), {'p': 1})

    def test_EVENT_09_shop_audit_bad_args_and_wrong_session(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with room(tmp_path) as service:
                h = Harness(service)
                service.products = {'p': dict(category_name='C', item_name='I', cmd='coin')}
                Shop(h.game, None).OpenItemDetailWindow('C', itemName='I')
                with self.assertRaises(TypeError):
                    h.game.shop('OpenNeteaseStoreGui', ['C'], {})
                for index, item in enumerate(h.game.queue):
                    req = dict(id=index, uid=0, operation='shop', params=item['params'])
                    self.assertEqual(service.request(req, 'client', 'old')['error'], 'lobby_player_offline')
                    service.request(req, 'client', 'guest-session')
                valid, invalid = service.audit
                self.assertTrue(valid['matched'] and valid['uid'] == 22 and valid['result'] is None)
                self.assertTrue(
                    invalid['api'] == 'OpenNeteaseStoreGui' and invalid['outcome'] == 'invalid_arguments'
                )
                self.assertTrue(invalid['session'] == 'guest-session' and not invalid['valid'])
                self.assertFalse(service.db.status()['pending_orders'])
