"""Python 2.7-compatible event tap. Preserve native subscriptions and their source."""
import time

EVENTS = ('StoreBuySuccServerEvent', 'lobbyGoodBuySucServerEvent', 'UrgeShipEvent',
          'RoomHostChangedServerEvent')


class Listeners(object):
    def __init__(self):
        self.items = []

    def attach(self, api):
        cls = api.GetServerSystemCls()
        listen, unlisten = cls.ListenForEvent, cls.UnListenForEvent
        namespace, system = api.GetEngineNamespace(), api.GetEngineSystemName()

        def track(obj, ns, name, event, owner, callback, *args, **kwargs):
            result = listen(obj, ns, name, event, owner, callback, *args, **kwargs)
            if ns == namespace and name == system and event in EVENTS and result is not False:
                self.forget(obj, event, owner, callback)
                priority = args[0] if args else kwargs.get('priority', 0)
                self.items.append((obj, event, owner, callback, priority))
            return result

        def remove(obj, ns, name, event, owner, callback, *args, **kwargs):
            result = unlisten(obj, ns, name, event, owner, callback, *args, **kwargs)
            if ns == namespace and name == system:
                self.forget(obj, event, owner, callback)
            return result

        cls.ListenForEvent = track
        cls.UnListenForEvent = remove
        destroy = getattr(cls, 'Destroy', None)
        if destroy:
            def cleanup(obj, *args, **kwargs):
                self.items[:] = [row for row in self.items if row[0] is not obj and row[2] is not obj]
                return destroy(obj, *args, **kwargs)
            cls.Destroy = cleanup

    def forget(self, obj, event, owner, callback):
        self.items[:] = [row for row in self.items if row[:4] != (obj, event, owner, callback)]

    def dispatch(self, event, payload):
        if event not in EVENTS:
            raise ValueError('unsupported lobby event')
        rows = [item for item in self.items if item[1] == event]
        errors = []
        for row in sorted(rows, key=lambda item: -item[4]):
            try:
                row[3](dict(payload))
            except Exception as exc:
                errors.append(repr(exc)[:256])
        return dict(event=event, source='simulated', engine_origin_verified=False,
                    listeners=len(rows), callbacks_completed=len(rows)-len(errors), errors=errors)


def notification(kind, entity):
    if kind in ('login', 'lobby-buy'):
        return ('lobbyGoodBuySucServerEvent', dict(eid=entity, buyItem=kind != 'login'))
    if kind not in ('store-buy', 'urge'):
        raise ValueError('unknown event')
    return ('UrgeShipEvent' if kind == 'urge' else 'StoreBuySuccServerEvent', dict(playerId=entity))


def audit(api, args, kwargs):
    try:
        string = basestring
    except NameError:
        string = str
    params = ('categoryName', 'itemName')
    values = dict(zip(params, args))
    valid = len(args) <= 2 and not set(kwargs).intersection(values)
    values.update(kwargs)
    valid = valid and set(values) == set(params) and all(isinstance(x, string) and x for x in values.values())
    def text(value):
        return value if isinstance(value, string) else repr(value)[:256]
    return dict(api=api, side='client', time=time.time(), valid=bool(valid),
                categoryName=text(values.get(params[0])), itemName=text(values.get(params[1])),
                args=[text(v) for v in args], kwargs=dict((k, text(v)) for k, v in kwargs.items()),
                result=None, outcome='simulated' if valid else 'invalid_arguments')
