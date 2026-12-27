"""Entry for the transient companion. No game-side I/O."""
from mod.common.mod import Mod
from . import ensure_installed, barrier
from .adapter import adapters

ensure_installed(barrier.identity, 'companion')


@Mod.Binding(name="McpyLobbyCompanion", version="1.0")
class Companion(object):
    @Mod.InitServer()
    def server(self):
        ensure_installed(barrier.identity, 'server')

    @Mod.InitClient()
    def client(self):
        ensure_installed(barrier.identity, 'client')
        game = adapters['client']
        if not hasattr(game, 'registered'):
            game.api.RegisterSystem('McpyLobbyCompanion', 'LobbyUI', 'mcpy_lobby_bootstrap.ui.LobbyUI')
            game.registered = True
