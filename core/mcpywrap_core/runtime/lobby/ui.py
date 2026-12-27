from .adapter import adapters

game = adapters['client']
api = game.api
Base = api.GetClientSystemCls()


class LobbyUI(Base):
    def __init__(self, namespace, name):
        Base.__init__(self, namespace, name)
        self.ListenForEvent(api.GetEngineNamespace(), api.GetEngineSystemName(),
                            'UiInitFinished', self, self.ready)

    def ready(self, args):
        game.ui = True
