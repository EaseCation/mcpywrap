"""Loaded only by the generated development BP, before any business entry."""
import json
from .game import Game

entries = set()
adapters = {}


def install(snapshot, barrier):
    try:
        import mod.server.extraServerApi as server
    except ImportError:
        server = None
    try:
        import mod.client.extraClientApi as client
    except ImportError:
        client = None
    for side, api in [('server', server), ('client', client)]:
        if api is not None:
            game = Game(json.loads(snapshot), barrier, side, entries)
            game.attach(api)
            adapters[side] = game
    return bool(adapters)


def guard(barrier, snapshot, identity, entry):
    if barrier.state == 'pending':
        barrier.install(identity, lambda: install(snapshot, barrier))
    barrier.ensure_installed(identity)
    if not adapters or any(game.api.GetEngineCompFactory is not game.factory for game in adapters.values()):
        barrier.state = 'failed'
        raise RuntimeError('lobby_api_not_intercepted')
    entries.add(entry)
