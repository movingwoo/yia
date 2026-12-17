"""Small control state replicated to slaves over the authenticated TLS stream."""

import json
import re
import time

from yia.settings import HOST_NAME


class Replica:
    def __init__(self, cfg, store):
        self.store = store
        self.key = "auto:" + cfg.token.split(":", 1)[0]
        self.routes = {}
        self.next_id = self.updated = 0
        if saved := store.state(self.key):
            self.restore(json.loads(saved))

    def restore(self, data):
        routes, offset, updated = data["routes"], data["offset"], data["updated"]
        if (
            type(offset) is not int
            or offset < 0
            or type(updated) is not int
            or not isinstance(routes, dict)
            or any(
                not re.fullmatch(r"-?\d+(?::\d+)?", k) or not HOST_NAME.fullmatch(v)
                for k, v in routes.items()
            )
        ):
            raise ValueError("잘못된 마스터 상태")
        self.routes, self.next_id, self.updated = routes, offset, updated

    def snapshot(self):
        return {"routes": self.routes.copy(), "offset": self.next_id, "updated": self.updated}

    def save(self):
        self.store.set_state(self.key, json.dumps(self.snapshot()))

    def offset(self):
        # Telegram can choose a new, non-sequential ID after a long idle period.
        return self.next_id if self.next_id and time.time() - self.updated < 86400 else None

    def received(self, next_id):
        self.next_id, self.updated = next_id, int(time.time())
        self.save()
