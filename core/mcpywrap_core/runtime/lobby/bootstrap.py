"""Shared Python 2.7/3 bootstrap contract. Copied verbatim into the transient BP."""


class Barrier(object):
    def __init__(self, identity):
        self.identity = identity
        self.state = 'pending'

    def install(self, identity, installer):
        if identity != self.identity:
            self.state = 'failed'
            raise RuntimeError('lobby_runtime_identity_mismatch')
        if self.state == 'installed':
            return
        if self.state != 'pending':
            raise RuntimeError('lobby_bootstrap_failed')
        self.state = 'installing'
        try:
            if installer() is not True or self.state != 'installing':
                raise RuntimeError('lobby_api_not_intercepted')
        except BaseException:
            self.state = 'failed'
            raise
        self.state = 'installed'

    def ensure_installed(self, identity):
        if identity != self.identity:
            self.state = 'failed'
            raise RuntimeError('lobby_runtime_identity_mismatch')
        if self.state != 'installed':
            self.state = 'failed'
            raise RuntimeError('lobby_bootstrap_order_violation')
