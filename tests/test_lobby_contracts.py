import unittest

from mcpywrap_core.lobby.contracts import (
    COMPONENTS,
    EVENT_FIELDS,
    EXPERIMENTAL_CODES,
    ROOM_FIELDS,
    SDK_VERSION,
    STORAGE_CODES,
)


class LobbyContractsTests(unittest.TestCase):
    def test_documented_and_experimental_contracts(self):
        self.assertEqual(SDK_VERSION, '3.10')
        self.assertEqual(
            ROOM_FIELDS, ('roomId', 'modId', 'playerCount', 'maxCount', 'ownerEntityId', 'ownerUid')
        )
        self.assertEqual(set(STORAGE_CODES), {None, 0, 2, 5})
        self.assertEqual(set(EXPERIMENTAL_CODES), {6})
        http = COMPONENTS['CreateHttp']
        self.assertEqual(http['LobbySetStorageAndUserItem'], ('callback', 'uid', 'orderId', 'entitiesGetter'))
        self.assertEqual(http['LobbyGetStorage'], ('callback', 'uid', 'keys'))
        self.assertEqual(http['QueryLobbyUserItem'], ('callback', 'uid'))
        self.assertTrue('GetUserData' not in http and 'CreateLobby' not in COMPONENTS)
        self.assertEqual(COMPONENTS['CreateNeteaseShop']['OpenItemDetailWindow'], ('categoryName', 'itemName'))
        self.assertEqual(EVENT_FIELDS['lobbyGoodBuySucServerEvent'], ('eid', 'buyItem'))
        self.assertTrue(
            EVENT_FIELDS['UrgeShipEvent'] == EVENT_FIELDS['StoreBuySuccServerEvent'] == ('playerId',)
        )
