"""ModSDK 3.10 snapshot. Field spelling and argument order are significant."""

SDK_VERSION = '3.10'
SCHEMA_VERSION = 1
PROFILE = 'netease-lobby-3.10'
ROOM_FIELDS = ('roomId', 'modId', 'playerCount', 'maxCount', 'ownerEntityId', 'ownerUid')
STORAGE_CODES = {0: 'success', 2: 'storage conflict', 5: 'order conflict', None: 'request failed'}
EXPERIMENTAL_CODES = {6: 'throttled'}
CODE6_DELAY_MS = 1000
KEY_LIMIT = 64
VALUE_CHARS = 1024 * 1024

COMPONENTS = {
    'CreateHttp': {
        'GetPlayerUid': ('playerId',),
        'LobbyGetStorage': ('callback', 'uid', 'keys'),
        'LobbyGetStorageBySort': ('callback', 'key', 'ascend', 'offset', 'length'),
        'LobbySetStorageAndUserItem': ('callback', 'uid', 'orderId', 'entitiesGetter'),
        'QueryLobbyUserItem': ('callback', 'uid'),
    },
    'CreateLobbyGame': {
        'GetPlayerRoomId': ('callback', 'uid'),
        'GetRoomMeta': ('callback', 'roomId'),
        'SetRoomMeta': ('key', 'value'),
        'GetRoomInfo': (), 'GetHostPlayerUid': (),
        'TransferRoomHost': ('playerId',), 'TransferRoomHostByUid': ('playerUid',),
        'KickPlayer': ('playerId', 'message'), 'KickPlayerByUid': ('uid', 'message'),
    },
    'CreateNeteaseShop': {'OpenItemDetailWindow': ('categoryName', 'itemName')},
    'clientApi': {'OpenNeteaseStoreGui': ('categoryName', 'itemName')},
}
EVENT_FIELDS = {
    'StoreBuySuccServerEvent': ('playerId',),
    'lobbyGoodBuySucServerEvent': ('eid', 'buyItem'),
    'UrgeShipEvent': ('playerId',),
    'RoomHostChangedServerEvent': ('newUid', 'newEntityId', 'oldUid', 'oldEntityId'),
}
ORDER_FIELDS = ('order_id', 'timestamp', 'cmd', 'product_count')

# Reserved identities shared with the release gate, without importing runtime.
COMPANION_UUID = '9ab06490-0511-4dd2-8f64-d453d9b79d80'
MODULE_UUID = 'f8ff385e-9de3-49ee-b734-879e5ad5fd1d'
BOOTSTRAP = 'mcpy_lobby_bootstrap'
OVERLAY_MARKER = 'mcpy-runtime-lobby-overlay-v1'
