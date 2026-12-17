from pathlib import Path

from yia.workspace import Workspace

from .models import ExecutionProfile, Refused, Route, SessionKey


def coordinates(key):
    chat, _, topic = key.external_id.partition(":")
    return int(chat), int(topic or 0)


class Router:
    def __init__(self, config, store):
        self.config, self.store = config, store

    def owns(self, key, *, selected=False):
        chat, topic = coordinates(key)
        if chat > 0:
            return True
        if chat != self.config.group or key.external_id == self.config.notify:
            return False
        if topic == 1:
            return self.config.general == 1
        binding = self.store.binding(chat, topic)
        return selected or bool(binding and binding["lane"] == "work")

    def bind(self, key, project):
        chat, topic = coordinates(key)
        if (
            chat != self.config.group
            or topic <= 1
            or topic == self.config.general
            or key.external_id == self.config.notify
        ):
            raise Refused("전용 프로젝트 토픽에서만 연결할 수 있어요.")
        if project is None:
            self.store.unbind(chat, topic)
            return "연결을 해제했어요."
        item = self.config.projects.get(project)
        if not item:
            raise Refused("/bind <프로젝트> · /projects 로 목록 확인")
        self.store.bind(chat, topic, "work", project, item.provider)
        return f"[{self.config.host}] {project} · {item.provider} 연결 완료"

    def resolve(self, key: SessionKey, *, selected=False):
        coords = coordinates(key)
        binding = self.store.binding(*coords)
        if not binding:
            if not self.owns(key, selected=selected):
                raise Refused("연결되지 않은 토픽이에요.")
            self.store.bind(*coords, "chat", None, self.config.chat)
        if binding and binding["lane"] == "work":
            item = self.config.projects.get(binding["project"])
            if not item or not item.path.is_dir() or item.path.resolve() != item.path:
                raise Refused("등록한 프로젝트 경로를 확인하세요.")
            profile = ExecutionProfile(
                "work", item.path, True, self.config.web, True, item.auto_allow, item.trusted_edits
            )
        else:
            profile = ExecutionProfile(
                "chat",
                self.config.workspace_dir,
                False,
                self.config.web,
                False,
                dm=key.channel == "telegram" and coords[0] > 0 and coords[1] == 0,
            )
        return Route(key, binding["provider"] if binding else self.config.chat, profile)

    def workspace_work(self, route, folder):
        if not route.profile.browse:
            raise Refused("폴더를 지정하는 작업은 DM에서만 가능해요.")
        root = Workspace(self.config.workspace_dir, Path.cwd()).project(folder)
        # Leave the browsing conversation intact. Never reuse an elevated thread for chat.
        return Route(
            route.key,
            route.provider,
            ExecutionProfile("work", root, True, "disabled", True, ephemeral=True, dm=True),
        )

    def switch(self, key, provider):
        if provider not in self.config.providers:
            raise Refused("사용 가능한 백엔드 " + ", ".join(self.config.providers))
        coords = coordinates(key)
        binding = self.store.binding(*coords)
        self.store.bind(
            *coords,
            binding["lane"] if binding else "chat",
            binding["project"] if binding else None,
            provider,
        )
        return f"{provider} 대화로 전환했어요."
